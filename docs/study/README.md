# 研究层（perunit_study）

TR4 第 3–4 步“拓扑比选与母联方式寻优”的计算。需求来源只有一份：[FRAMEWORK.md](FRAMEWORK.md)（框架正文 v1.8；实施中确认的事项已写入，变更对照见其第 12.1–12.5 节）。
假设值登记在 [ASSUMPTIONS.md](ASSUMPTIONS.md)，遗留待办在 [TODO.md](TODO.md)，与内核的分工见 [ADR-0009](../adr/0009-study-layer.md)。

## 交付状态

| 段 | 内容 | 状态 |
| --- | --- | --- |
| E1 | 用 perunit 复算 TR4 已发布的 54 个断面，与 pandapower 3.5.6 逐母线比较 | 完成，结果见 [results/e1.json](results/e1.json) |
| E2 | 四套拓扑的存活矩阵，不带控制，离网每岛指定一台平衡点 | 完成，结果见 [results/e2/](results/e2/) |
| E3 | 带控制重算矩阵（主变 OLTC、电容器投切、离网储能控制所在段 35 kV 母线电压、并网储能补无功；离网有功按下垂分摊、单台构网岛等时、全部储能充电到限时限光伏），Ik max 与 ip 扫描，Ik min 扫描（只记录） | 完成，结果见 [results/e3/](results/e3/) |
| E4 | 最少方式覆盖（有外网优先并网，框架 v1.8 第 8.1 节）、判据表、双指标与七级排序（第 3 级为不间断供电负荷比例）、电动机起动校核 | 完成，结果见 [results/e4/](results/e4/)；交付稿 [STEP3.md](STEP3.md)、[STEP4.md](STEP4.md) |
| 敏感性：变流器短路贡献系数 | E5 中提前做的一项：系数 1.0、0.9、0.8、0.7 下重做 Ik max 扫描、并入矩阵、重做 E4 的覆盖与排序 | 完成，结果见 [results/sc_factor/](results/sc_factor/)；基准结论仍按系数 1.0 |
| E5 | 假设敏感性：框架第 11 节逐项、每次只改一项，看排序和最优拓扑的最少方式集合是否改变 | 完成，结果见 [results/e5/](results/e5/)；报告 [E5.md](E5.md) |
| E6 | 离网下垂潮流与“每岛指定一台平衡点”做法的对比（频率偏差是记录项）；静态电压稳定裕度（记录项） | 完成，结果见 [results/e6/](results/e6/)；报告 [E6.md](E6.md)。**2026-12-09 起正式矩阵按下垂分摊**（框架 v1.7 第 6.1 节） |
| R1–R5 | 结果再利用：间隔包络、失效归因与设计杠杆、保护可行性预筛、运行方式转换图、加权年网损。只读 E3–E5 的结果，不新增求解 | 完成，结果见 [results/r/](results/r/)；报告 [R.md](R.md)。**存活矩阵、排序、判据表没有改动** |
| K1、K2 | 序网与不对称短路（单相接地、两相、两相接地） | 引擎自 2026-12-18 起提供（`Kernel.short_circuit(net, fault="1ph" \| "2ph" \| "2ph-g")`，见 [S 报告](../reports/S.md)）；**本研究没有用它做过评估** |
| K4、时序 | 变流器限流电流源迭代、时序潮流 | 只留接口（`perunit_study.interfaces`），调用即报 `NotInThisStage` |

## 输入

两个仓库的检出目录，本仓库不复制其中的文件，只在输出里记录提交号和文件哈希。

| 输入 | 仓库 / 分支 | 提交 |
| --- | --- | --- |
| 四套拓扑、合法方式、事故、外网可用状态、建网脚本、54 个已发布断面 | `BMGBMZZZZZ/cases`，`claude/vigilant-cerf-szirgg`（在 `ae237e1` 之上加"研究用更正"：柴发 10.5 kV、x″d 0.18 p.u.，主变有载调压和两侧断路器；已并入 main `d2032ed`，文件树与本提交相同） | `7777b9c655ad84718b68429df16ac50fad60288b` |
| 42 张典型断面的元件级有功 | `BMGBMZZZZZ/typical-operation-section`，`claude/modest-franklin-xdqzri` | `538d1bdfebd2bce95655e2a036b4b73dfe12cc0f` |

E1 需要先在 cases 检出目录里解包发布数据：

```bash
python -X utf8 projects/tr4/local_case.py unpack
```

## 运行

环境按 `validation/requirements.lock` 建（含 pandapower 3.5.6），再装本仓库的 wheel（`cargo xtask python` 会构建并安装）。

```bash
python -m perunit_study e1 --cases <cases 检出目录> --out docs/study/results/e1.json
```

```bash
python -m perunit_study e2 --cases <cases 检出目录> --sections <typical-operation-section 检出目录> --out <输出目录> --processes 4
```

```bash
python -m perunit_study e3 --cases <cases 检出目录> --sections <typical-operation-section 检出目录> --out <E3 输出目录> --processes 4
```

```bash
python -m perunit_study e4 --e3 <E3 输出目录> --cases <cases 检出目录> --sections <typical-operation-section 检出目录> --out <输出目录>
```

```bash
python -m perunit_study sc-factor --e3 <E3 输出目录> --cases <cases 检出目录> --sections <typical-operation-section 检出目录> --out <输出目录>
```

```bash
python -m perunit_study e5 --e3 <E3 输出目录> --cases <cases 检出目录> --sections <typical-operation-section 检出目录> --out <输出目录> --work <临时目录> --processes 4
```

```bash
python -m perunit_study e6-droop --e3 <E3 输出目录> --cases <cases 检出目录> --sections <typical-operation-section 检出目录> --out <输出目录> --work <临时目录> --processes 4
```

```bash
python -m perunit_study e6-margin --e3 <E3 输出目录> --cases <cases 检出目录> --sections <typical-operation-section 检出目录> --out <输出目录> --processes 4
```

```bash
python -m perunit_study r --e3 <E3 输出目录> --e4 <E4 输出目录> --e5 <E5 输出目录> --e5-work <E5 的临时目录> --cases <cases 检出目录> --sections <typical-operation-section 检出目录> --out <输出目录>
```

`r` 不解潮流、不算短路，约 10 s。它读 E3 的 `cells.csv`、E5 的 `--work` 目录下各变体的矩阵（都不入库，所以先在本机跑 E3、E4、E5）；不给 `--e5`、`--e5-work` 时 R2 只做归因。

`e5`、`e6-droop`、`e6-margin` 都以一次 E3 运行为基准（要读 `cells.csv`，所以先在本机跑 E3），并核对该次运行的配置与当前配置一致。`e5 --only <项>` 只跑指定的项；`e6-droop --percent 2` 把各台下垂系数统一换成 2%。`--work` 下是各变体的矩阵，体积大，不入库。

这三条命令默认少解潮流，结果不变（做法和核对见 [ASSUMPTIONS.md](ASSUMPTIONS.md) 第 15 节）：

- 同一算例只解一次：一个格子的潮流只取决于“断面 × 事故 × 方式 × 电压带档”，外网可用状态只决定哪些方式允许、用哪一档电压带。离网方式在四种外网状态下是同一个算例，解一次、四格共用。
- `e5` 的 `recompute` 只重算备选值够得着的那部分格子，其余取 E3 的矩阵：PCC 功率因数只重算并网方式；35 kV 正常电压带只重算按正常带判定的格子；调压范围先看 E3 写出的 `tap_range.json`，分接头控制从未碰到新旧范围的边界时一格也不用重算。
- `e6-droop --also-percent 2 5`：各台系数统一缩放时分摊不变、Δf 与 R 成正比，其他系数的汇总由这一次求解换算，写成 `droop_<系数>_percent_summary.json`（带 `made_from`），不另解潮流。逐台系数不相等（`by_source`）时拒绝换算，要用 `--percent` 单独求解。
- 三条命令都有 `--full`：逐格独立求解、不取 E3 的格子，用来复核上面几条。
- 配置 1.8 起 E3 也默认“同一算例只解一次”（2026-12-09 确认），`e3 --full` 逐格求解作校核：四套拓扑的全部输出文件逐字节相同。

四核实测（2026-12-09，全量，配置 1.8）：`e5` 约 19 min（22 个备选值，其中 OLTC 目标与死区三个要整表重算），`e6-droop` 连同 2%、5% 约 6 min（含按指定平衡点另解一遍离网格子作对比），`e6-margin` 约 12 s。

交叉验证（把求解器换成 pandapower 重解 E3 的矩阵，与 E3 逐列比较；报告见 [CROSSCHECK.md](CROSSCHECK.md)）：

```bash
python -m perunit_study cross-check --e3 <E3 输出目录> --cases <cases 检出目录> --sections <typical-operation-section 检出目录> --out <输出目录> --processes 4
```

全量四核约 2 h（pandapower 未装 numba）。结果（**在配置 1.6-E6 上做的，配置 1.7、1.8 没有重做**；1.8 的矩阵与 1.7 逐字节相同）：66,528 格的判定与起约束作用的判据全部相同；ip 因对 IEC 60909 方法 c 的读法不同最多差 0.25 kA；164 格电容器或分接头状态不同（152 格对称镜像、12 格是零交换功率下电容器规则没有死区；这两处在配置 1.7 里已改）。

E4 读 E3 的 `matrix.csv`；`sc-factor` 还要读 E3 的 `cells.csv`（没有入库），所以要先在本机跑 E3。`sc-factor` 约 0.5 min：每个系数一次 Ik max 扫描（594 个“方式 × 事故”）和一次 E4，不重解潮流。四核实测（2026-12-09，配置 1.8）：E3 约 5 min（同一算例只解一次；逐格求解约 16 min），E2 约 0.4 min，E4 约 17 s；E1 约 1.3 min。全链合计约 33 min（E3 逐格求解时约 45 min），其中 `e5` 占 19 min。E3 最初约 78 min，其中 Rust 求解只占约 3%，其余是每次潮流把 pandapower 表转成求解器数组、再把结果写回 DataFrame 的开销；`kernel` 现在只转换一次、之后逐格同步，结果表按求解器返回的数组保存，输出与改动前逐字节相同（173 个文件比对）。`--config` 可以换一份配置文件，缺键或要求了后续阶段才有的功能会直接报错。

## 输出

| 文件 | 内容 |
| --- | --- |
| `<T>/matrix.csv` | 存活矩阵：一行一个场景（断面 × 外网可用状态 × 事故），一列一个方式。列是母联与 PCC 的全部组合，合法性按事故后的网络判；列名带 `*` 的是无事故时不合法的组合（只在事故打破环网后可用）。格子写作 `P\|裕度` 或 `F:起约束作用的判据\|裕度`；该外网状态不允许的方式留空。另有 `dispatch` 列（匹配 / 事故后未再调度）和 `covered` 列（是否至少有一个方式通过） |
| `<T>/cells.csv` | 每个格子一行：通过与否、全部不通过的判据、每条判据的裕度和明细、平衡点、最低/最高电压、最大负载率、网损、自动动作后变位的开关。约 20 MB，不入库，可由上面的命令重新生成 |
| `summary.json` | 各拓扑的规模、通过率、按判据的不通过格子数、按“事故类 × 有无外网”的覆盖情况；输入文件的 SHA-256 和提交号；配置全文快照及其哈希；软件版本。不带时间戳，同样的输入和配置逐字节相同 |

E3 在同样三个文件之外多出：

| 文件 | 内容 |
| --- | --- |
| `<T>/ik_max.csv` | Ik max 扫描：一行一个“事故 × 方式”，35 kV、10 kV 的最大 Ik″ 和峰值电流 ip、最严母线、是否超过额定值、只由变流器供电的母线数及其 Σk·In 上界（按上界判定） |
| `<T>/ik_min.csv` | Ik min 扫描（只记录）：一行一个“事故 × 方式”，35 kV、10 kV 只计电压源的最小 Ik″ 及所在母线、变流器 Σk·In、场站 35 kV 主母线的短路比、单相接地电容电流 |
| `<T>/control_effect.csv` | 控制前后判定不同的格子：前后结论、最低/最高电压、投入的电容器、档位 |
| `<T>/tap_range.json` | 分接头控制用到的范围：试过的最远档位、单次调压的最多轮数、被范围挡住的格子数。`e5` 据此判断换一个调压范围是否需要重算 |
| `<T>/capacitor_step.csv` | 电容器单组投切引起的电压变化量（框架 5.1、5.2，判据 ±4%）：一行一个“方式 × 电容器组 × 投或切”，格子数、所在母线的最大变化量和中位数、全网最大变化量及其母线和场景。逐格的数值（含并网修正量和参与判定的值）在 `cells.csv` 的 `cap_step_*` 列 |
| `summary.json` | 另含控制统计（动了档位、投了电容器、未静止的格子数、储能调压与并网储能补无功的格子数）、控制前后对比（含逐条新增判据去掉后的覆盖数）、短路扫描统计、Ik min 扫描统计、PCC 功率因数统计、电容器单组投切的统计 |

E4：

| 文件 | 内容 |
| --- | --- |
| `ranking.csv` | 四套拓扑的七级排序和双指标（含不间断供电负荷比例、事故后保留电源容量）。`summary.json` 另有不含第 3 级的六级排序（`ranking_without_uninterrupted_load`），以及每套拓扑有外网的场景里有并网方式通过、只能离网的各有多少（`with_grid`，框架 v1.8 第 8.1 节） |
| `criteria_table.csv` | 判据表：每个“外网状态 × 事故”用哪个方式、适用于哪些断面、不用基准方式的原因。排第一的拓扑的那份 |
| `switching.csv` | 基准方式到各覆盖方式的倒闸顺序（先分后合）。同上 |
| `<T>/criteria_table.csv`、`<T>/switching.csv` | 每套拓扑各自的判据表和倒闸顺序（名次可以并列） |
| `<T>/cover.csv` | 最少方式集合：每个方式的开关位、与基准方式差几个开关、覆盖多少场景（离网方式在有并网方式通过的有外网场景里不计） |
| `<T>/uncovered.csv` | 没有任何方式通过的场景及原因 |
| `<T>/motor_start.csv` | 电动机起动校核：起动前后 10 kV 电压、档位、电容器、离网时储能电流与限流倍数之比 |

`sc-factor`（变流器短路贡献系数的敏感性，系数取 `sensitivity.converter_contribution_factors`）：

| 文件 | 内容 |
| --- | --- |
| `ranking.csv` | 每个系数下四套拓扑的七级排序、方式集合 |
| `thresholds.csv` | 在某个系数下超过额定短路电流的“方式 × 事故”：各系数下的 10 kV 最大 Ik″、是否通过、按相邻两个系数线性插值得到的过限系数（估计值） |
| `summary.json` | 每个系数的排序、各拓扑的方式集合、覆盖情况、短路扫描统计；名次在哪两个系数之间变化；E3 输入（`matrix.csv`、`cells.csv`）的哈希和配置快照 |
| `factor_<系数>/e3/<T>/ik_max.csv` | 该系数下的 Ik max 扫描，格式同 E3 |
| `factor_<系数>/e3/<T>/matrix.csv` | 该系数下的存活矩阵，格式同 E3。不入库，哈希记在 `summary.json` 的 `matrix_sha256` |
| `factor_<系数>/e4/` | 该系数下的 E4 输出（不含电动机起动校核） |

`e5`（假设敏感性，项目取 `sensitivity.cases`）：

| 文件 | 内容 |
| --- | --- |
| `sensitivity.csv` | 一行一个“假设 × 备选值”：四套拓扑的名次及是否改变、基准最优拓扑的最少方式集合及是否改变、各拓扑覆盖场景数和加权暴露时长及其变化量、（涉及时）电动机起动校核的最低电压，结论“robust / sensitive” |
| `summary.json` | 基准与每个备选值下的排序、各拓扑的方式集合和双指标；敏感、稳健的项目清单；E3 输入的哈希、配置快照、依据文件（框架正文、`criteria.json`）的版本号与提交号 |

`e6-droop`（离网下垂潮流与指定平衡点做法的对比）：

| 文件 | 内容 |
| --- | --- |
| `droop.csv` | 一行一个有潮流解的离网格子：电气岛数、其中多台分摊的岛数、各岛稳态频率偏差（Hz，“参考电源:偏差”）、最大偏差的绝对值、各构网电源的分摊（MW）与设定值、到限的电源、限光伏的量、标注（超过 ±0.5 Hz 或无稳态频率）、有功平衡残差；两种平衡做法各自的通过与否和起约束作用的判据 |
| `droop_differences.csv` | “指定平衡点”与“下垂分摊”通过与否不一致的格子，列同上 |
| `droop_summary.json` | 汇总：最大频率偏差及所在工况、标注数、不一致格子数；离网格子按指定平衡点另解一遍时 E4 的覆盖与排序（`if_the_matrix_were_switched.balancing_source`，只作对比）与本版（`with_droop`）并列；哈希、配置快照、依据文件版本 |
| `droop_<百分数>_percent_summary.json` | 下垂系数备选值（2%、5%）下的同一份汇总 |

`e6-margin`（静态电压稳定裕度，记录项）：

| 文件 | 内容 |
| --- | --- |
| `margin.csv` | 最优拓扑 × 最少方式集 × 全部场景，一行一个格子：有解的最大负荷倍数、负荷裕度（%）、是否到上限、该倍数下的最低电压及母线、求解次数、E3 是否通过 |
| `margin_summary.json` | 裕度最小的 10 个格子（全部格子、E3 通过的格子各一份）、到上限的格子数、没有潮流解的格子数；哈希、配置快照、依据文件版本 |

`r`（结果再利用，口径见 [ASSUMPTIONS.md](ASSUMPTIONS.md) 第 18 节）：

| 文件 | 内容 |
| --- | --- |
| `r1_envelope.csv` | 间隔包络：一行一个“拓扑 × 范围 × 对象”，最大负荷电流、最大 Ik″、最小 Ik″（并网、离网）、最低和最高电压，每个极值带出处格子。分辨率是电压等级，不是逐对象 |
| `r2_attribution.csv`、`r2_levers.csv` | 不通过格子按“判据 × 设备 × 事故类 × 外网状态”计数的前 10 项；E5 每项改动挽回和丢掉的格子数、覆盖率与暴露时长的变化、排序是否改变 |
| `r3_protection_screen.csv` | 保护可行性预筛：一行一个“拓扑 × 方式 × 对象”，最小短路电流 ÷ 最大负荷电流及标记。只做标记，不进矩阵 |
| `r4/nodes.csv`、`r4/edges.csv`、`r4/state_to_mode.csv`、`r4/graph.svg` | 最优拓扑最少方式集的转换图：节点、每对方式的最短合法开关序列、运行状态对应表、示意图 |
| `r5_annual_losses.csv`、`r5_sections.csv` | 加权年网损（MWh），按拓扑和年组；逐断面明细。不参与排序 |
| `summary.json` | 汇总、输入哈希、配置快照、依据文件版本号与提交号 |

> **2027-01-01 重新发布。** `e1.json`、`e2/`、`e3/`、`e4/`、`sc_factor/`、`e5/`、`e6/`、`r/` 和交接包 `pf_handover/T4/` 已用修正后的内核全部重算，替换了 2026-12-09 的版本。原因：修正前的内核在最小短路电流里也乘了发电机修正系数 K_G。按他人对 IEC 60909-0:2016 的引文（标准正文没有核对），修正系数只用于最大短路电流；PowerFactory 的最小值也不乘，它的离网最低值（10 kV 4.857764 kA，35 kV 1.794618 kA）与重算值相同。
>
> | 项（离网） | 原值 | 现值 |
> | --- | --- | --- |
> | 10 kV 最低 Ik″ (kA)，T1、T2 / T3、T4 | 4.99 / 4.91 | 4.86 / 4.78 |
> | 35 kV 最低 Ik″ (kA)，四套拓扑 | 1.86 | 1.79 |
> | 最低短路比，T1、T2 / T3、T4 | 0.57 / 0.56 | 0.55 / 0.54 |
> | 相差最多的工况 (kA)：10 kV / 35 kV | 10.38 / 2.25 | 9.81 / 2.16 |
> | R3 预筛的最低比值（门槛 1.5） | 3.46 | 3.34 |
>
> 原值偏大 2.8%～5.8%，对靠最小短路电流起动的保护偏不安全，**引用过原值的保护校核要重看**。没有变的：存活矩阵每一格的判定，覆盖率，最少方式集合，排序 T4 > T3 > T2 > T1，并网各行的最小短路电流。最大短路电流最多差 0.0013 kA，峰值最多差 0.0018 kA。
>
> 没有重算的：`crosscheck/`（配置 1.6-E6 的存档），以及 PowerFactory 一侧的 `pf_exports/`、`pf_compare/`（2026-12-10 对照的原始凭证，其中的引擎列仍是原值；用新交接包重做的结果见 [REPORT_DRAFT 第 6.5 节](powerfactory/REPORT_DRAFT.md)）。

入库的结果在 [results/](results/)：`e1.json`、`e2/`、`e3/`、`e4/` 中除 `cells.csv` 以外的全部文件；`e5/`、`e6/` 的全部文件（`e6/droop.csv` 约 8 MB，以 `gzip -n -9` 压缩为 `droop.csv.gz` 入库，解压后与命令的输出逐字节相同）；`sc_factor/` 中除各系数的 `matrix.csv` 以外的全部文件；`r/` 的全部文件。

## 结构

| 模块 | 作用 |
| --- | --- |
| `matrix` | 框架 8.4 的通用结构：行、列、判定函数都可替换。E2 的行是场景、列是方式；第 5–8 步换行、列、判定函数即可 |
| `state`、`solve` | 框架 9.3 的求解函数：网络 + 输入状态 → 结果 + 输出状态。状态 = 档位、电容器投切状态、开关位（含接地变开关；主变两侧用输入里的断路器，没有时退回虚拟开关）、并网储能的无功设定值。场景扫描每次从初始状态出发；时序潮流把输出状态接到下一步输入即可，本阶段不做 |
| `topology` | 事故后的连通关系与自动动作：母线故障跳闸、柴发开关跟随出力、负荷站单独成岛、接地变联锁 |
| `criteria` | 框架 5.1 的判据，每条一个函数，阈值全部读配置 |
| `kernel` | 调用内核的三个入口：建网、解潮流、算短路。研究层只经这里碰内核。解潮流走“短路径”：网络表只转换一次，之后改哪格同步哪格；`PERUNIT_STUDY_CHECK_TABLES=1` 时每次求解前与重新转换的结果核对 |
| `control` | 框架第 6 节的控制外环：电容器投切、并网储能补无功、主变档位，求解函数外面再包一层迭代；另算电容器单组投切的电压变化量 |
| `sc` | Ik max 与 ip 扫描、Ik min 扫描（IEC 60909-0:2016），变流器按电流源；短路比、单相接地电容电流 |
| `cover` | 最少方式覆盖的精确枚举 |
| `e4` 中的排序 | 七级：两级覆盖率、不间断供电负荷比例、方式数、开关次数、事故后保留电源容量、裕度 |
| `sensitivity` | E5：逐项扰动假设，重判或重算矩阵，再做 E4 的覆盖与排序并与基准比较 |
| `droop` | 有功—频率下垂的分摊：给定全岛构网电源的有功总量，解出频率和各台出力（含限幅）。`solve` 用它做离网格子的有功平衡，并在全部到下限时限光伏 |
| `e6` | 离网格子的下垂潮流与两种平衡做法的对比；负荷倍数二分求静态电压稳定裕度 |
| `reuse` | R1–R5：只读 E3–E5 的结果，重新汇总；不调用内核 |
| `sc_factor` | 变流器短路贡献系数的敏感性扫描：只换短路判据重判 E3 的矩阵，再做 E4 的覆盖与排序 |
| `motor` | 电动机起动校核 |
| `e1`–`e4` | 四段交付 |
| `inputs`、`config`、`provenance` | 读输入、读配置、记哈希 |
| `interfaces` | 后续阶段的接口占位 |

## 测试

```bash
cargo xtask python
```

研究层的测试在 `python/tests/study/`，随上面这一步一起跑。不依赖外部数据的单元测试直接运行；E1 对拍、E2 小算例（T1、三张断面、528 个格子）、E3 与 E4 的小算例（同样的三张断面）、系数扫描的小算例（重判的矩阵与整套重算逐字节相同）、短路与 pandapower 的对拍、T4 站间线路停运后合两台母联的算例、缓存建网与逐次建网的一致性、手算算例需要两个检出目录：

R 段的测试在 `test_reuse.py`：每项一个可手算的小算例（两回 0.4 kA 电缆和 25 MVA 主变的包络、五个不通过格子的归因、挽回格子的计数、比值与门槛、两三个开关的最短合法序列、两张断面的年损耗 600 + 552 = 1152 MWh），另有 T4 最少方式集的转换图。

E5、E6 的测试：下垂分摊的四个手算算例和小网络上的三条验收（单构网岛与指定平衡点逐位相同、有功平衡、到限后其余继续分摊）在 `test_droop.py`；两母线系统鼻点的手算算例和小算例上的裕度、下垂汇总在 `test_e6.py`；重判与整套重算的一致性在 `test_sensitivity.py`。

```bash
export PERUNIT_STUDY_CASES=<cases 检出目录> PERUNIT_STUDY_SECTIONS=<typical-operation-section 检出目录>
```

没有设置时这些测试跳过；CI 里设了 `PERUNIT_STUDY_REQUIRE_DATA=1`，缺数据即失败。
