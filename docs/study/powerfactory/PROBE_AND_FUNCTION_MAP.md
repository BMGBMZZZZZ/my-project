# TR4 T4 · PowerFactory 2024 研究包｜第一次交付：探针报告与功能对照表

> 中间成果，Markdown。版本 v0.1（2026-12-09），首版，全文均为本次新增。
> **本文件涉及的 PowerFactory 内容全部未在 PowerFactory 中运行过**，对应关系只依据 DIgSILENT 官方公开资料（第 3 节列出出处），凡公开资料没写到的一律标“待我核对”。
> 按任务约定，本次只交探针报告和功能对照表（含建网方式选择），交付后停下等确认；第二、四、五、六部分未开工。

---

## 0 结论先行

1. **可以开工，但有 3 个问题必须先由你答复**（第 5 节）：许可模块清单（尤其 Scripting and Automation，没有它所有研究包脚本都跑不了）；全年逐时元件级曲线怎么来；引擎参考结果选取规则在“方式—工况”上的歧义。
2. 探针没有触发任何一种“停下问我”的情况：框架正文找到且唯一（v1.8，只在默认分支）；未合并分支上没有更高版本的框架、判据或研究层；正式成果只有一版（配置 1.8）。
3. 建网方式选 **手工建网**（第 4 节）：PowerFactory 的类名、属性名在官方公开资料里查不到，脚本或 DGS 文件的每个字段都会是“待我核对”；T4 去掉直流侧后约 90 个对象，手工量可控，包 0 的固定注入潮流对照可以逐母线、逐支路定位录入错误。
4. 官方资料显示：**PowerFactory 2024 的 Python/DPL 属于高级功能 “Scripting and Automation”，不在基础包内**。这是全部研究包的前提，务必在许可清单里确认。

---

## 1 探针报告

### 1.1 对照表

| 项目 | 本提示词的说法 | 实际情况 | 采用哪个 |
| --- | --- | --- | --- |
| 默认分支 | — | `main`，最新提交 `b5dad08`（2026-12-09 16:33 +0800，PR #15 合并） | `main@b5dad08` |
| 远程分支 | “全部远程分支” | 18 条（见 1.2）。领先 `main` 的只有两条：`claude/lucid-hawking-lgizu4`（1 个提交，旧版 TODO，配置 1.5）、`claude/wonderful-cray-1trpgw`（8 个提交，内核 S2 不对称短路，未合并） | 均不采用；不含更高版本的框架、判据、研究层 |
| PR | 已合并 / 未合并各做了什么 | PR #1–#15 全部已合并，无未合并 PR（见 1.3） | — |
| 框架正文 | “框架正文” | `docs/study/FRAMEWORK.md`，**v1.8**（2026-12-09，定稿），只有 `main`（及与其同点的两条分支）是 v1.8；其余分支为 v1.3–v1.6 旧版 | v1.8 |
| 假设清单 | “假设清单” | `docs/study/ASSUMPTIONS.md`（Q1–Q42 及第 16–18 节，已写入框架 v1.4–v1.8）；框架第 11 节为正文版 | 两者，以框架为准 |
| 判据配置 | “最新判据配置” | `python/perunit_study/config/criteria.json`，`"version": "1.8"`（提交 `43513a6`）；cases 仓库另有母本 `criteria.example.json` v1.6 | 1.8 |
| 研究层子包 | “研究层子包” | `python/perunit_study/`（只有一个副本，无独立版本号，随配置 1.8） | `main` 上的版本 |
| 最优拓扑 | TR4 最优拓扑 | **T4**（排序 T4 > T3 > T2 > T1，七级排序，`docs/study/STEP4.md`、`results/e4/ranking.csv`） | T4 |
| 最少方式集 | “最少方式集” | **5 个方式、7 次开关：T4-M19、M21、M20、M22、M23**（`results/e4/T4/cover.csv`）。注意：旧版 TODO（lucid-hawking 分支）写的是 4 个方式，已过时 | 5 个方式 |
| 母联判据表 | “母联判据表” | `results/e4/T4/criteria_table.csv`（外网状态 × 事故 → 首选/备选方式、开关位、起约束判据；有外网先排并网方式） | 是 |
| 正式存活矩阵 | “正式存活矩阵” | `results/e3/T4/matrix.csv`：1,848 场景 × 24 方式 = 29,568 格（提交 `3b813f7`） | 是 |
| 离网平衡做法 | “采用的离网平衡做法” | **下垂分摊**（框架 v1.7 第 6.1 节）：岛内在运储能、已带出力柴发按 P = P0 − (Pn/R)·Δf/fn 分摊，R = 4%；假设二次调频恢复额定频率；单台构网岛等时；全部储能充电到限时同比例限光伏。E2 基线和电压稳定裕度仍按每岛一台平衡点 | 下垂分摊 |
| 每格保存的求解结果 | “每个格子保存了哪些求解结果” | 见 1.4。**每格只存判定码、起约束判据和最小裕度**；母线电压、支路潮流、网损、档位逐格都没有存 | 引擎参考结果须重算（第二部分） |
| 短路扫描 | 结果、方法、限流倍数 | `results/e3/T4/ik_max.csv`（264 行 = 11 事故 × 24 方式）、`ik_min.csv`（只记录）。IEC 60909-0:2016 等效电压源法，c_max = 1.1（内核），κ 按方法 C；外网 1016 MVA、X/R 10；并网时柴发退出，离网每岛一台柴发取包络；变流器一律按电流源 **k·In 与电压源部分按幅值算术相加**（偏保守的上界）；**限流倍数：储能 1.5、光伏 1.2**，贡献系数 1.0；纯变流器岛按 Σk·In 上界判定。逐方式只存各电压等级最严母线的 Ik″、ip，不是逐母线 | 是 |
| 网络数据来源 | 来源文件及版本 | cases 仓库 `projects/tr4/topology-study/topologies/T4/network.json`，schema 1.1.0，`source_version_mark` VER00004；正式成果用的是 cases `7777b9c`，SHA-256 `92a6a73f…`；cases `main` 现为 `d2032ed`，**该文件与 `7777b9c` 逐字节相同**（哈希一致）。含“研究用更正”9 项（GEN_A 10.5 kV、两台柴发 x″d 0.18、主变 OLTC ±3×2.5%、主变两侧 4 台断路器） | cases `7777b9c` 的文件 |
| 第 1 步全年逐时曲线 | 另一仓库的最新位置与格式 | 仓库 `fsm-mg`（`main@28ad3ad`）：`projects/tr4/delivery/p_curves.csv`（`9fe1014`，2026-12-07）与 `delivery_day/p_curves.csv`（`92ee7fc`，2026-12-07，较新），各 4 个组（Y0001、Y0010、WORST_EVENT、MAX_IMPORT_EVENT）。第 2 步的适配副本 `typical-operation-section/projects/tr4/input/p_curves.csv` 合并为 7 个组（Y0001、Y0010、ISL_DAY_Y0001/Y0010、ISL_NIGHT_Y0001/Y0010、ISL_DAY_CURT_Y0001）。**格式：8,760 行，列名 `<组>__<列>`，每组是按类型汇总的有功（P_PV、P_WT、P_BESS、P_DG、P_GRID、P_LOAD_IMP、P_LOAD_NON，MW，发出为正）+ 状态列（STATE G/I/D/B、SOC 等）。没有元件级逐时曲线** | 见第 5 节问题 2 |
| 第 2 步典型断面 | 最新位置与格式 | `typical-operation-section/projects/tr4/out/tr4_element_P.csv`：42 张断面 × 18 个元件的有功（MW，发出为正）；权重在 `tr4_sections.csv` 的 `weight_h`；电动机起动前状态 `tr4_motor_start.csv`。正式成果用 `538d1bd`，`main` 现为 `791a69e`，**`out/` 下文件未变**（哈希一致） | `538d1bd` 的文件 |
| 许可模块 | “【由我填写】” | 未填写 | 第 5 节问题 1 |

### 1.2 远程分支（最后提交时间）

| 分支 | 最后提交 | 相对 `main` | 说明 |
| --- | --- | --- | --- |
| `main` | 2026-12-09 16:33 +0800 | — | 默认分支 |
| `claude/busy-heisenberg-bsbx7i` | 同 `main` | 0 / 0 | 本次工作分支 |
| `claude/modest-franklin-vy11rf` | 2026-12-09 08:09 UTC | 落后 1 | PR #10/12/14/15 来源，已合并 |
| `claude/eloquent-sagan-l37xcr` | 2026-12-09 02:07 UTC | 落后 16 | PR #13，已合并 |
| `claude/e5-e6-speedup` | 2026-12-08 19:56 UTC | 落后 26 | PR #11，已合并 |
| `claude/vigilant-cerf-szirgg` | 2026-12-08 16:12 UTC | 落后 31 | PR #9，已合并 |
| `claude/lucid-hawking-lgizu4` | 2026-12-08 07:51 UTC | **领先 1**、落后 40 | 只有旧版 `TODO.md`（配置 1.5），已被 `main` 的 TODO 第五版取代 |
| `claude/eloquent-cannon-arj74p` | 2026-12-08 02:44 UTC | 落后 46 | PR #6/#7，已合并 |
| `study-layer-v1` | 2026-12-07 14:09 UTC | 落后 51 | PR #5，已合并 |
| `claude/wonderful-cray-1trpgw` | 2026-12-03 12:57 UTC | **领先 8**、落后 59 | 内核 S2：序网、不对称短路、变流器限流（ADR-0009 草案），**未合并**，只动内核与内核测试 |
| `archive/main-2026-12-07` | 2026-12-01 | 落后 59 | 存档分支，指向 `30f8f0c`，不动 |
| `m2s-short-circuit`、`m2-real-networks`、`m2-generic-elements`、`exp-differentiable`、`m1-power-flow`、`exp-diagnostics`、`m0-foundation` | 2026-11-30 至 12-01 | 均落后 | PR #1–#4 等早期内核里程碑与实验分支 |

### 1.3 PR

| PR | 状态 | 内容 |
| --- | --- | --- |
| #1–#3 | 已合并 2026-12-01 | 内核 M0 基础、M1 潮流、M2 真实网络 |
| #4 | 已合并 2026-12-01 | 内核 M2S 三相短路 |
| #5 | 已合并 2026-12-07 | 研究层 v1：E1 复算、E2 存活矩阵、E3 控制与短路扫描、E4 覆盖与排序 |
| #6、#7 | 已合并 2026-12-08 | 柴发不并列、10.5 kV、按外网状态定基准方式；框架 v1.4，第 3、4 步定稿 |
| #8 | 已合并 2026-12-08 | x″d 0.18、变流器系数扫描、电容器步长记录（配置 1.5） |
| #9 | 已合并 2026-12-08 | 框架 v1.6：新判据、储能控制、排序级、E3 提速 |
| #10、#11 | 已合并 2026-12-08 | E5 假设敏感性、E6 下垂潮流与负荷裕度；E5/E6 提速 |
| #12 | 已合并 2026-12-09 | E3 矩阵换 pandapower 求解交叉验证（配置 1.6-E6） |
| #13 | 已合并 2026-12-09 | R1–R5 结果再利用 |
| #14、#15 | 已合并 2026-12-09 | 配置 1.8“有外网优先并网”，框架 v1.8；2026-12-09 答复记录 |

### 1.4 正式成果的位置与内容（全部在 `docs/study/results/`，配置 1.8）

| 成果 | 文件 | 每行/每格保存的内容 |
| --- | --- | --- |
| 存活矩阵 | `e3/T4/matrix.csv` | 每格 `P\|裕度` 或 `F:判据\|裕度`（如 `F:interlock`、`F:short_circuit\|-0.0726`）；行带断面、外网状态、事故、“匹配/未再调度”、是否覆盖 |
| 控制效果 | `e3/T4/control_effect.csv` | 控制前后判定、最低/最高电压、投入的电容器、档位（只对控制改变了结果的格子） |
| 电容器单组投切 | `e3/T4/capacitor_step.csv` | 按方式 × 电容器汇总的 ΔU（记录项） |
| 档位范围 | `e3/T4/tap_range.json` | 档位绝对值最大 1，最多 2 轮 |
| 离网下垂结果 | `e6/droop.csv.gz` | 每个离网格子：各电源 P、P0、到限、限光伏量、Δf |
| 短路 | `e3/T4/ik_max.csv`、`ik_min.csv` | 事故 × 方式：各电压等级最严母线的 Ik″、ip、裕度；Ik min、SCR、电容电流（只记录） |
| 覆盖、判据表、切换 | `e4/T4/cover.csv`、`criteria_table.csv`、`switching.csv` | 方式集合 5 个方式及开关位；外网状态 × 事故 → 方式；切换序列 |
| 电动机起动 | `e4/T4/motor_start.csv` | 8 个起动状态 × 方式的压降 |
| 汇总与快照 | `e3/summary.json`、`e4/summary.json` | 输入提交号与哈希、配置全文快照、版本 |

**由此带来的约束**：第二部分第 8 条的“引擎参考结果”（母线电压、支路潮流、网损、逐母线短路电流）在仓库里不存在，必须用引擎按配置 1.8 对选定格子重解后导出；第四部分第 1 条“重解核对”的对象只能是判定码与裕度。

### 1.5 T4 网络的元件数量（`network.json`）

| 类别 | 数量 | 说明 |
| --- | --- | --- |
| 母线 | 32 | 35 kV 14、10 kV 2、0.8 kV 4（光伏箱变低压）、0.69 kV 4（储能箱变低压）、1.5 kV 8（直流侧，框架第 2 节规定不建模） |
| 线路 | 10 | 含站间线路Ⅰ/Ⅱ、集电线路 |
| 变压器 | 10 | 主变 2（35/10 kV，25 MVA，Yd11，35 kV 侧 OLTC ±3×2.5%）；储能箱变 4（35/0.69 kV，25.7 MVA，Dy11）；光伏箱变 4（35/0.8 kV，28 MVA，Dy11） |
| 变流器 | 8 | 储能 4（25.2 MVA，k = 1.5）、光伏 4（25.6 MVA，k = 1.2） |
| 柴发 | 2 | GEN_A、GEN_B，33.75 MVA，10.5 kV，x″d 0.18（研究用更正）；数据里中性点 15 Ω，框架 7.4 第 3 条要求按不接地建模 |
| 负荷 | 4 | Ⅰ/Ⅱ段重要、一般各 1 |
| 电动机 | 2 | MOTOR_I、MOTOR_II |
| 电容器 | 4 | 5 Mvar × 4 |
| 接地变 | 2 | ZIG_I、ZIG_II，中性点 50.5 Ω |
| 外网 | 2 | GRID_35_MINE、GRID_35_NEW，711.2–1016 MVA，X/R 10 |
| 开关 | 31 | 含 PCC 2、母联 3、接地变 2、主变两侧 4 |
| 电池、光伏阵列 | 4 + 4 | 直流侧对象，不建模 |
| 事故 | 11 | 无事故、站间线路Ⅰ/Ⅱ、主变Ⅰ/Ⅱ、6 个母线故障 |
| 方式 | 24 | 母联 3 个 × PCC 三态 |

### 1.6 能否开工

**能开工**，前提是第 5 节三个问题得到答复。探针没有发现需要停下的三种情况。另有两点只提醒、不阻塞：

- 不对称短路在引擎侧只存在于未合并的 `wonderful-cray` 分支；`main` 的引擎只有三相短路。所以第六部分“包 4 对短路扫描结果”只能对三相 Ik″、ip，不对称短路只出 PowerFactory 侧结果，没有引擎对照。
- 为读取官方资料，本会话新建了个人云环境 `my-project`，只放行 `www.digsilent.com`、`digsilent.com`、`www.digsilent.de` 三个域名（`.com` 站点返回的是 `*.digsilent.de` 证书，资料实际取自 `.de`）。

---

## 2 功能对照表

把握程度：**高** = 官方资料逐字写明该功能；**中** = 官方资料写明了功能类别，具体用法、选项需核对；**低** = 官方资料没写到，凭推断，必须核对。所需模块名称按 PowerFactory 2024 产品说明书。

### 2.1 自带功能能覆盖的需求

| # | 研究需求（第 3–8 步） | 对应的自带功能 | 所需许可模块 | 交接包需提供的数据 | 把握 | 需要你核对的点 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 运行方式管理：5 个方式的全部开关位（含 PCC、3 台母联、接地变、主变两侧） | 运行方式 Operation Scenario（Study Case 中定义），Scenario Manager | 基础包 | 运行方式表 | 中 | 开关分合位是否作为运行方式数据记录（官方 FAQ 只说“改变部分元件属性”）；否则改用 Variation |
| 2 | 潮流 + 主变 OLTC：10 kV 母线目标 1.00 p.u.、死区 ±1.25%、35 kV 侧抽头、并列同步调档、柴发构网时闭锁 | 潮流 Load Flow 的自动调档（tap controller，可远方控制） | 基础包 | 档位范围、步长、目标、死区、受控母线、闭锁条件 | 中 | 两台主变并列的主从（master/slave）调档设置；“柴发构网时闭锁”无法自动判断，只能按方式在运行方式里设置 |
| 3 | 电容器自动投切：并网按 PCC 功率因数 0.95、离网保电压 | 潮流的投切并联补偿控制（switched shunt controller） | 基础包 | 组数、容量、控制目标与容差 | 中 | 能否以 PCC 支路功率因数为控制量；**本项目“最低电压母线先投、离网枚举使储能无功最小”的规则不是 PowerFactory 的算法，结果会不同，只报告差异** |
| 4 | 离网储能控制所在段 35 kV 母线电压、按额定容量分担无功 | 站控制器 Station Controller（远方电压控制、多机无功分配） | 基础包 | 被控母线、分担系数、无功限值 | 中 | 分配方式是否支持“按额定容量比例” |
| 5 | 并网储能补 PCC 功率因数到 0.95、只发不吸 | 站控制器 cosφ / Q 控制 | 基础包 | 目标、容差、上下限 | 低 | 能否把 PCC 支路作为控制点并只补缺额；做不到则列入 2.2 |
| 6 | 离网多电源有功分摊（下垂，二次调频恢复额定频率，单机岛等时） | 潮流有功控制：二次 / 一次调频（Secondary and primary control）、分布式平衡 | 基础包 | 各电源 Pn、下垂 4%、有功上下限、P0 | 中 | 选项名称；“按二次调频、参与系数 ∝ Pn”与下垂 4% 统一时分摊比例相同，到限后再分配的处理是否一致；Δf 是否可输出 |
| 7 | 预想事故 + 事后自动动作（接地变投入、主变两侧开关断开） | 预想事故分析 Contingency Analysis：故障案例 Fault Case、补救措施 Remedial Action Schemes、开关规则 | Contingency Analysis | 事故表、每个事故的事后动作 | 中 | 事后动作写成故障案例里的多条开关事件，还是写成 RAS；时间相位选单相位还是多相位 |
| 8 | 全年逐时计算（第 5 步：时刻 × 方式，带控制状态记忆） | 准动态仿真 Quasi-Dynamic Simulation + 时间特性 ChaTime（可读外部 CSV 文件） | Quasi-Dynamic Simulation | 逐时曲线、方式日历 | 高（功能）/ 低（状态记忆） | **上一时刻的档位、电容器状态是否带到下一时刻**（官方资料未写；带时间延迟的调档官方给的是 QDSL 示例模型）；调档、投切次数需从结果文件逐时刻的档位、组数统计 |
| 9 | 三相短路 Ik″ max/min、ip（IEC 60909-0:2016，κ 方法 C） | 短路计算 Short-Circuit，IEC 60909（含 2016 版） | 基础包 | 外网 S″k、X/R，c 系数取标准值 | 高 | 方法 C 的选项名；“并网时柴发退出、离网每岛一台柴发取包络”要用运行方式实现 |
| 10 | 不对称短路（两相、两相接地；35 kV 离网电阻接地的单相接地） | 短路计算，各故障类型 | 基础包 | 零序参数（线路 r0/x0/c0、接地变 x0、中性点电阻） | 高 | 接地变（Z 型）建模方式：带中性点电阻的接地变压器还是 NEC/NER（官方 FAQ：NEC/NER 为无类型元件） |
| 11 | 不接地系统的单相接地（10 kV 全部、35 kV 并网）：电容电流 | 短路计算（完全法 Complete Method 计入线路电容） | 基础包 | 线路零序电容 | 低 | 不接地系统里 IEC 60909 法与完全法分别给出什么量；**10 kV 没有电缆零序电容数据（TODO N6），结果会接近 0**；上级电网电容不在模型内 |
| 12 | 变流器短路贡献（k·In 电流源，储能 1.5、光伏 1.2） | 静止发电机 Static Generator 的短路模型；IEC 60909:2016 的变流器电流源；完全法的“动态电压支撑” | 基础包 | 限流倍数、额定容量 | 中 | 参数名称与输入方式；**引擎是“幅值算术相加”的上界，PowerFactory 按相量叠加，两者必然不同，只报告差异** |
| 13 | 保护动作校验（定值由你配置，脚本只批量运行） | 保护功能：短路追踪 Short-Circuit Trace、保护审核 Protection Audit、稳态动作时间 | Protection Functions（时间过流；距离保护另需） | 方式表、故障点、故障类型 | 中 | 用 Protection Audit 还是逐个短路 + 读继电器动作时间；导出项名称 |
| 14 | 电压稳定裕度 | PV 曲线 PV curves calculation（临界点） | Transmission Network Tools（带事故时另需 Contingency Analysis） | 负荷增长方式（全部负荷同倍数、恒功率因数） | 中 | 负荷与电源的缩放选项能否只放大负荷；本项目是“控制冻结、平衡点理想”的口径，PV 曲线的结果含义可能不同。**本任务的研究包列表没有这一项，暂不做包** |
| 15 | 电动机起动静态压降 | 电动机起动 Motor Starting（稳态起动） | Motor Starting Functions | 起动倍数 6、起动功率因数 0.2 | 中 | **本任务的研究包列表没有这一项，暂不做包** |
| 16 | 网损、年网损 | 潮流结果；准动态仿真的统计报告 | 基础包 / Quasi-Dynamic Simulation | — | 高 | — |
| 17 | 批量运行、数据放入与结果取出（全部研究包的前提） | Python（含无界面 Engine 模式）、DPL | **Scripting and Automation**（2024 版列为高级功能） | 公共接口配置 | 高 | **你的许可是否包含该模块** |
| 18 | 时间特性的导入 | ChaTime 读外部 CSV；或 DGS 导入特性 | 基础包 | 逐时曲线 CSV | 高 | 时间列格式、分隔符 |

### 2.2 自带功能做不到、只能靠脚本自行实现的需求（本次不实现）

| 需求 | 原因 | 本次怎么处理 |
| --- | --- | --- |
| 全部储能充电到限时同比例限光伏（框架 6.1） | 是本项目定义的再调度规则，不是潮流的控制功能 | 包 0 直接注入引擎算出的限光伏后出力；包 2 不复现 |
| 纯变流器孤岛按 Σk·In 上界判短路（框架 7.2） | 超出 IEC 60909 的工程扩展，框架自述“没有统一标准” | 不实现；包 4 只导出 PowerFactory 对这类岛能给出的量（可能无结果） |
| 变流器贡献按幅值算术相加 | 引擎的保守上界做法 | 不实现；第六部分只报告差异 |
| 离网电容器枚举（16 种组合取储能无功最小）、并网“最低电压母线先投” | 本项目的控制规则 | 不实现；差异只报告 |
| 最少方式覆盖、七级排序、母联判据表、定值区最少覆盖（第 7–8 步） | 组合优化，属本项目框架本身 | 不实现（引擎已有）；PowerFactory 侧只提供逐格原始结果 |
| 按本项目判据判定通过 / 不通过、裕度 | 判据是本项目的 | 研究包只导出原始量；判定只在引擎侧 |
| 并离网切换、合环冲击等暂态 | 范围之外（RMS/EMT） | 不做 |

---

## 3 依据（DIgSILENT 官方公开资料，2026-12-09 读取）

| 资料 | 出处 | 用于 |
| --- | --- | --- |
| PowerFactory 2024 Product Specification（2024-01） | [下载页](https://www.digsilent.de/en/downloads.html) “PowerFactory 2024 Product Specification” | 2.1 全部行的功能与模块归属（基础包：潮流、短路、运行方式、DGS；高级功能：Contingency Analysis、Quasi-Dynamic Simulation、Protection Functions、Transmission Network Tools、Motor Starting、Scripting and Automation） |
| PowerFactory 2024 Highlights | 同上 | 2024 版新增项 |
| Software Editions and Licensing | [官网](https://www.digsilent.de/en/software-editions-licensing.html) | 许可类型；Demo 版不含 DGS 和导出 |
| Functions / 各功能页 | [Functions](https://www.digsilent.de/en/functions.html)、[Load Flow](https://www.digsilent.de/en/load-flow-analysis.html)、[Short-Circuit](https://www.digsilent.de/en/short-circuit-analysis.html)、[Contingency](https://www.digsilent.de/en/contingency-analysis.html)、[Quasi-Dynamic](https://www.digsilent.de/en/quasi-dynamic-simulation.html)、[Protection](https://www.digsilent.de/en/protection-functions.html)、[Transmission Network Tools](https://www.digsilent.de/en/transmission-network-tools.html)、[Data Converters](https://www.digsilent.de/en/data-converter.html)、[Network Model Management](https://www.digsilent.de/en/data-management.html)、[Scripting and Automation](https://www.digsilent.de/en/scripting-and-automation.html) | 同上（官网页面是现行版本，与 2024 说明书不一致处以说明书为准） |
| 官方 FAQ | [What are Operation Scenarios](https://www.digsilent.de/en/faq-reader-powerfactory/what-are-operation-scenarios.html)；[activate scenarios one by one](https://www.digsilent.de/en/faq-reader-powerfactory/how-can-i-access-all-operational-scenarios-in-my-project-activate-them-one-by-one-and-do-some-calculation.html)；[characteristics from an external file](https://www.digsilent.de/en/faq-reader-powerfactory/how-can-i-set-characteristics-using-an-external-file.html)；[time characteristic via Python](https://www.digsilent.de/en/faq-reader-powerfactory/how-can-i-assign-a-time-characteristic-to-an-element-using-python-script.html)；[Python in unattended mode](https://www.digsilent.de/en/faq-reader-powerfactory/how-to-use-python-in-unattended-mode-to-work-with-powerfactory.html)；[isolated / unsupplied areas](https://www.digsilent.de/en/faq-reader-powerfactory/what-do-unsupplied-areas-and-isolated-areas-mean.html)；[pre-fault voltages of SC methods](https://www.digsilent.de/en/faq-reader-powerfactory/how-are-the-pre-fault-voltages-for-the-different-short-circuit-analysis-methods-determinated.html)；[NEC/NER](https://www.digsilent.de/en/faq-reader-powerfactory/how-can-i-model-a-neutral-earthing-compensator-or-resistor.html)；[microgrid with QDS](https://www.digsilent.de/en/faq-reader-powerfactory/how-can-i-analyse-a-micro-grid-with-pv-diesel-generator-and-battery-using-quasi-dynamic-simulation.html)；[QDSL automatic tap changer](https://www.digsilent.de/en/faq-reader-powerfactory/do-you-have-a-qdsl-model-for-an-automatic-tap-changer.html) | 1、6、8、10、11、17、18 行的用法 |

用户手册（User Manual）、技术参考（Technical Reference）、脚本参考（Scripting Reference）需要登录下载，**没有读到**。凡类名、属性名、命令名，本次一律没有写入，第二次交付时集中写进公共接口配置并逐项标“待我核对”。

---

## 4 建网方式：选手工建网

| 考虑项 | 手工建网 | 建网脚本（Python） | DGS 导入文件 |
| --- | --- | --- | --- |
| 元件数量与工作量 | 去掉直流侧后约 90 个对象：24 条交流母线、10 线路、10 变压器、8 静止发电机、2 同步机、4 负荷、2 电动机、4 电容器、2 接地变、2 外网、31 开关。约半天到一天 | 一次写好，重复运行无工作量 | 同左 |
| 对接口或格式的把握 | 不需要：你按对话框录入 | 低：类名、属性名、单位约定在公开资料里查不到 | 低：DGS 的版本与字段定义在用户手册里，公开资料只说明它支持 CSV / XML / ODBC |
| “待我核对”的项数 | 0（数据表本身的假设值除外） | 约 100 项属性名与单位 | 同量级 |
| 出错后定位的难度 | 包 0 固定注入潮流逐母线、逐支路对照，偏差直接落到具体元件 | 属性名错会报错停下，好查；**单位或语义错（kV/V、%/p.u.、正负方向）静默出错**，同样靠包 0 定位 | 同脚本 |
| 与后续脚本共用接口配置 | 不共用 | 共用 | 部分共用 |
| 许可依赖 | 无 | Scripting and Automation | 基础包（Demo 版不支持） |

**选手工建网。** 理由：属性层面的把握不足，选脚本或 DGS 会把约 100 项“待我核对”的字段压在建网这一步；手工建网的错误能被包 0 定位到元件。建网数据表会按 PowerFactory 对话框的录入顺序排列各列（列名用本项目的工程名称和单位，不冒充属性名），并附建网核对清单（各类元件数量、各电压等级母线数、负荷与电源总容量、每台变压器的变比和接线组别）。

手工建网时需要你按框架决定的三处（第二次交付的数据表里会单列）：柴发中性点按不接地（数据为 15 Ω，框架 7.4 第 3 条）；直流侧不建，变流器作为交流侧静止发电机；接地变按 Z 型加 50.5 Ω 中性点电阻。

---

## 5 需要你答复的问题（答复后开始第二次交付）

1. **许可模块清单。** 至少确认这几项有没有：Scripting and Automation（没有则全部研究包脚本都无法运行，第五部分整体跳过）；Contingency Analysis（包 2）；Quasi-Dynamic Simulation（包 3）；Protection Functions（包 5）。另外 Transmission Network Tools、Motor Starting Functions 是否要求做包（本任务的包列表里没有）。
2. **全年逐时的元件级曲线怎么来。** 第 1 步只给了按类型汇总的逐时有功（fsm-mg 4 个组，第 2 步适配后 7 个组），元件级有功只在 42 张断面上存在（由第 2 步的分配表得到）。框架没有写逐时分解规则，我不自定。请指定：用哪个年组（例如 Y0001）；按什么规则分到 18 个元件（例如沿用第 2 步 `allocation.json` 的比例和 `split_motor.py` 的电动机拆分）；每个小时用最少方式集里的哪个方式（例如按该小时的 STATE 和判据表的无事故首选方式）。
3. **引擎参考结果的选取规则有歧义。** “每个方式各取无事故的并网、离网工况各一个”：T4 的 5 个方式里 M21 本身是离网方式，其余 4 个都是并网方式，一个方式没有“并网、离网”两种工况。我的理解是“每个方式取它适用的外网状态下的无事故通过格子”（并网方式取 BOTH 或对应单路外网，离网方式取 NONE），各取一个。是否这样理解？取哪张断面（例如裕度最小的一张）？
