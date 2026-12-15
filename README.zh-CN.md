# perunit（标幺）

**用 Rust 编写、可直接读取 pandapower 网络的电力系统稳态计算引擎。**
内核做两件事：潮流（power flow）和 IEC 60909 三相短路；内核之上有一个 Python 研究层，
做场景 × 运行方式的批量扫描、控制外环和判据评判。

[English](README.md) | 简体中文

> **状态（2026-12-15）：内核功能冻结，研究层在用。** 计算内核（Rust 各 crate 与 Python 包
> `perunit`）完成里程碑 M0–M2 与 M2S，于 2026-12-01 验收，此后不再加新功能；2026-12-07 起在内核之上
> 增加了研究层 `perunit_study`，内核因此有了第一个使用者（见[研究层](#研究层perunit_study)）。
> 增加研究层之前的 `main` 保留在分支 `archive/main-2026-12-07`。pre-alpha，未发布到 crates.io 或 PyPI。
>
> `perunit.runpp(net)` 对 pandapower 网络做交流潮流并写回 pandapower 的结果表，覆盖开关、线路、
> 双绕组与三绕组变压器、阻抗元件、电压相关负荷、静态发电机、储能、电动机、发电机、外部电网、直流线路、
> 并联元件和 ward 等值；支持无功限值、直流潮流和快速解耦法。`perunit.calc_sc(net)` 按
> IEC 60909-0:2016 计算三相短路电流。两者都与 pandapower 3.5.6 对拍过：按 pandapower 的读法，
> 其网络库中试过的 57 个网络有 56 个潮流结果一致（剩下一个两者都不收敛）；短路电流在所有比较过的网络上
> 一致，其中约 700 个是随机网络。

<!-- 首屏预留位，等有真实内容再填：
     演示动图（对 pandapower 网络执行 `pu.runpp(net)`：M1 起已可录制），
     基准图（M3：可复现的性能基准）。 -->

## 现在能用的部分

```python
import pandapower.networks as pn
import perunit as pu

net = pn.case118()
pu.runpp(net)        # 与 pandapower.runpp 一样填充 net.res_bus、net.res_line ……
```

有两处 perunit 默认与 pandapower 的读法不同，因为 pandapower 的读法不符合物理：变压器负的
`i0_percent`（按容性处理；pandapower 丢掉符号）和电压相关负荷（每个负荷用自己的 ZIP 份额；
pandapower 按母线取平均）。case118 含这样的变压器，所以上面的调用得到的电压与 pandapower
不同，最大相差 0.014 p.u.。传入 `negative_i0="pandapower", voltage_dependent_loads="pandapower"`
后，pandapower 网络库 57 个网络中有 56 个的所有结果表每一列都与 pandapower 一致，最大偏差 8e-8
（见 [M2 报告](docs/reports/M2.md)，其中也列出了两者仍然不同的情形）。尚未建模的内容不会被悄悄忽略，
而是点名拒绝：`NetworkError: the network has elements that perunit does not model yet:
svc (1 row)`、`load[3].p_mw has no usable value`、
`line[5] has no series reactance, which a DC start divides by`。

再往下一层是求解内核，层级相当于 pandapower 内部的 `newtonpf`：输入节点导纳矩阵（Ybus）、
注入功率和节点类型。

```python
import numpy as np
import pandapower as pp
import pandapower.networks as pn
import perunit as pu

net = pn.case118()
pp.runpp(net)                              # 由 pandapower 形成 Ybus 和 Sbus
k = net._ppc["internal"]

vm = np.abs(k["V"])                        # 平衡节点和 PV 节点取电压设定值，
vm[k["pq"]] = 1.0                          # 其余节点取 1.0 p.u.，
v0 = vm * np.exp(1j * np.angle(k["V"][k["ref"][0]]))   # 相角统一取平衡节点相角

res = pu.newton_pf(k["Ybus"], k["Sbus"], v0, k["ref"], k["pv"], k["pq"])
print(res.converged, res.iterations, abs(res.v - k["V"]).max())   # True 4 2.0e-10
```

Rust 侧，对仓库内的 pandapower 参考算例求解：

```text
$ cargo run --release --example kernel -- case118
case118: 118 buses, 181 unknowns
  structure analysis      104.3 us
  Newton solve            316.4 us  (3 steps)
  mismatch per step   2.6e0 -> 1.3e-1 -> 3.3e-4 -> 5.8e-9 p.u.
  against pandapower  |dVm| <= 1.4e-10 p.u., |dVa| <= 2.4e-8 deg
  (reference: pandapower solved to 1e-10 p.u. in 4 steps; this run stops at 1e-8)
```

### 目前的对比数据

同一输入（即 pandapower 交给自身内核的参数）下的单次内核调用，单位毫秒，单线程：

| 算例 | 节点数 | pandapower 3.5.6（numba） | lightsim2grid 1.3.1（KLU） | perunit（纯 Rust） |
|---|---:|---:|---:|---:|
| case30 | 30 | 2.585 | 0.114 | 0.082 |
| case118 | 118 | 3.392 | 0.335 | 0.355 |
| case300 | 300 | 6.709 | 0.924 | 1.655 |
| case1354pegase | 1 354 | 25.378 | 4.106 | 8.903 |

请注意这组数据的边界。它比的是内核，不是 `runpp` 全流程；是单次调用，不是批量计算——
批量场景下 lightsim2grid 有专门复用计算结果的类，而 perunit 内核没有（研究层的批量循环是 Python 写的，
逐次调用 `runpp`，不复用分解）。
并且从几百个节点起，perunit 的默认构建比 lightsim2grid **慢**，差距来自线性求解器：
纯 Rust 的 faer 对 KLU。可选的 KLU 后端可以补上这个差距，代价是需要 C 工具链并引入
LGPL 依赖。硬件、版本、全部七个算例和复现命令见 [M0 报告](docs/reports/M0.md)。

## 计算内核：原理与技术特点

### 计算链路

```text
pandapower 表        模型层            编译层              数值契约            求解层          结果表
（工程单位）   ──►  perunit-model ──► perunit-compile ──► PfProblem（p.u.）──► perunit-solve ──► net.res_*
                                        │                                                      ▲
                                        └────────── Provenance：矩阵的行、支路 ↔ 元件 ──────────┘
```

1. **模型层**：按列存储的元件表，列名、单位和语义与 pandapower 一致
   （[ADR-0004](docs/adr/0004-model-data-layout.md)）。
2. **编译层**：把元件变成数。拓扑处理（闭合的母线开关把两条母线并成一行；断开的线路开关加辅助节点；
   不经线路或变压器连到参考节点的部分不参与计算）；元件模型标幺化（线路 π 型，变压器 T 型，
   含变比、移相分接头和特性表，三绕组变压器，ZIP 负荷等）；形成节点导纳矩阵 Ybus、计划注入和电压设定值。
   同时生成 `Provenance`：数值问题的每一行、每条支路对应哪些元件，以及哪些元件被排除和原因。
3. **数值契约**（[ADR-0005](docs/adr/0005-numeric-contract-v1.md)）：编译层与求解层之间唯一共享的
   数据结构。一律是系统基准容量 `base_mva` 和各母线额定电压下的标幺值；凡与电压成线性关系的
   （并联支路、线路充电、恒阻抗负荷份额）都进 Ybus，恒电流负荷份额单列，恒功率部分是计划注入；
   电压设定值随初值向量传递，求解器不得改动。
4. **求解层**：只看到矩阵、节点类型和注入，连"变压器"这个类型名都引用不到。

### 算法

| 计算 | 原理 | 实现要点 |
|---|---|---|
| 牛顿-拉夫逊潮流（`algorithm="nr"`） | 极坐标、功率失配方程。未知量：非参考节点相角，其后是 PQ 节点电压幅值；方程：非参考节点 ΔP，其后是 PQ 节点 ΔQ | 收敛判据是标幺功率失配的无穷范数严格小于 `tolerance_mva`（默认 1e-8 p.u.，基准 100 MVA 时即 1e-6 MVA）。默认初值取直流潮流相角，因此带有变压器移相（接线组别 150° 的配电网从平启动出发会发散） |
| 步长控制（`"nr_damped"`） | 不能使失配下降的牛顿步折半，直到下降，最小到 1/1024 | 普通迭代收敛时两者步数相同；不存在解时如实报告不收敛 |
| 快速解耦（`"fdxb"`、`"fdbx"`） | 相角跟有功、幅值跟无功，各用一个迭代中不变的矩阵 | 两个矩阵各分解一次，每步两次三角回代；失配按精确式计算，所以收敛到的是原问题的解，不是近似问题的解；线性收敛 |
| 负荷水平延拓（`init="continuation"`） | 全部注入乘以 0 到 1 的水平，上一水平的解作下一水平的初值 | 直接求解因初值不好而失败时可用；满负荷无解时给出能解到的最高水平 |
| 直流潮流（`rundcpp`） | 一次线性求解得到相角 | 同时用于牛顿法的初值 |
| 无功限值（`enforce_q_lims=True`） | 外环：越限的电压控制节点放弃电压、按限值注入，从刚得到的电压出发重解，直到没有节点越限 | 在控制层实现，内核每次调用仍只解一个潮流；放弃了电压的节点不再恢复，与 pandapower 相同 |
| 三相短路（`calc_sc`） | IEC 60909-0:2016 故障点等效电压源法：I″k = c·Un / (√3·\|Zkk + Zf\|)，Zkk 为故障点自阻抗，由 Y·z = e_k 解出 | 导纳矩阵分解一次，每个故障点一次回代；复数方程组化为两倍阶数的实方程组，任何实数 LU 后端都能用。峰值电流 ip 的系数 κ 按方法 B 或方法 C（等效频率），热等效电流 Ith；网络变压器阻抗校正系数 K_T；全功率变流器按 k 倍额定电流的电流源计入（只用于最大短路电流） |

线性代数都经过一个小接口 `SparseLu`（[ADR-0002](docs/adr/0002-linear-solver.md)）：对稀疏结构做一次符号分析，
每个矩阵做一次数值分解，原地求解，以及转置求解。默认后端是 faer 的 simplicial（left-looking）LU，
对 A + Aᵀ 做 AMD 排序；可选后端 KLU 在首次分解后沿用主元顺序重分解。

### 技术特点

下表每一项都给出依据和边界。"先进"在这里指有据可查的工程性质，不是指速度。

| 特点 | 做法 | 依据 | 边界 |
|---|---|---|---|
| 兼容性是被测试的契约 | 在导纳矩阵、求解器、结果表三个层面与 pandapower 3.5.6 提交入库的参考结果对拍；阈值 1e-6 p.u.、1e-4° | 网络库 57 个网络中 56 个每列一致，最大偏差 8e-8；短路在约 700 个随机网络上一致（[M2](docs/reports/M2.md)、[M2S](docs/reports/M2S.md) 报告） | 对拍证明的是"与 pandapower 一致"，不是"符合标准"；短路有七处做法与 pandapower 一致但是否符合标准存疑 |
| 不静默忽略 | 未建模且会改变结果的元件、缺失的参数，一律报错并点名到表和行 | `NetworkError` 的测试；[ADR-0005](docs/adr/0005-numeric-contract-v1.md)"求解的问题不得少于被要求编译的网络" | 只覆盖 pandapower 潮流和短路会读的列 |
| 与 pandapower 的差异有记录、可切换 | 两处默认读法不同（变压器负的 `i0_percent`、电压相关负荷），可用参数切回 pandapower 的读法；短路的差异逐条写在报告里 | M2、M2S 报告的差异清单 | 默认结果因此在部分网络上与 pandapower 不同（case118 最大 0.014 p.u.） |
| 分层由编译器强制 | 编译层和求解层只共享数值契约这一个 crate | crate 依赖图（[ADR-0001](docs/adr/0001-layered-architecture.md)） | — |
| 结构只分析一次 | 未知量编号、雅可比稀疏结构、符号分析、全部工作数组在构造求解器时完成；迭代中原地重填雅可比的数值。求解器可复用于节点类型和 Ybus 结构相同的任何问题 | 重复求解零内存分配，由 `crates/perunit-solve/tests/allocations.rs` 检查 | 只对纯 Rust 后端有此检查；带步长控制的迭代会分配；利用这一点的 Rust 批量层（M3）没有做 |
| 无解与"看似收敛"分开 | 每次求解前检查每个电气岛都有参考节点，否则点名报错 | 没有这个检查时，初值恰好满足方程的悬空岛会被当成收敛 | — |
| 结果可追溯到元件 | `Provenance` 记录数值问题每一行、每条支路背后的元件 | 结果表就是通过它写回的 | 诊断功能（M4）只有原型 |
| 元件模型只写一遍，对数类型泛型 | 模型是 `Real` trait 上的函数：代入 `f64` 得导纳，代入对偶数（dual number）得导纳对参数的导数，同一套公式（[ADR-0006](docs/adr/0006-generic-element-models.md)） | 每个模型有一项测试，把对偶数导数与中心差分逐项比较 | 从结果表回到元件表的灵敏度没有做成功能；`SparseLu` 的转置求解为伴随法预留，尚无使用者 |
| 默认构建为纯 Rust、宽松许可证 | 不依赖系统库；内核可编译为 WebAssembly | gzip 后 38 kB、零导入的 wasm 模块，在 Node 和 Chromium 中运行过 | 比 KLU 慢，见下 |

成熟度：牛顿法、快速解耦、延拓和 IEC 60909 等效电压源法都是成熟算法，这里没有算法上的新东西；
新的是上表这些工程性质的组合。可微模型和可解释诊断属于探索方向，只有原型（`experiments/`）。

**不领先的地方**同样明确：几百个节点以上，默认构建的单次求解比 lightsim2grid（KLU）慢约一倍
（见上文对比数据，case1354pegase：8.9 ms 对 4.1 ms），差距在线性求解器；没有 Rust 批量层、没有分解复用的批量接口；
没有零序网络，因此没有不对称短路和三相不平衡潮流。

## 研究层（`perunit_study`）

`python/perunit_study/` 是内核之上的另一个 Python 包，与 `perunit` 装在同一个 wheel 里
（额外依赖 `perunit[study]`）。它引用 `perunit`，`perunit` 不引用它。它是为一项微电网拓扑比选研究写的，
输入格式和控制规则都按那项研究定，**不是通用工具**；这里只说明它在内核之上补了哪些计算。

| 功能 | 做法 |
|---|---|
| 行 × 列 × 评判函数的通用结构 | 例如行是场景（运行断面 × 外网可用状态 × 事故），列是运行方式（母联与并网点状态的组合），每格给出通过与否、起约束作用的判据和裕度 |
| 状态显式的单次求解 | `网络 + 输入状态 → 结果 + 输出状态`，状态是分接头档位、电容器组数和开关位置；内核在两次调用之间不保存状态 |
| 事故后的自动动作 | 故障母线的断路器跳开、电气岛识别、接地变压器断路器的联锁规则 |
| 控制外环 | 主变有载调压（OLTC）、电容器投切、离网时储能变流器控制母线电压、并网时储能补无功。都是包在内核潮流外面的循环 |
| 离网下垂潮流 | 岛内没有平衡节点，频率是未知量；各构网电源按 P = P0 − (Pn/R)·(f − fn)/fn 分摊有功，到限值的电源停在限值上。网络按额定频率取参数 |
| 短路扫描 | 运行方式 × 事故后网络的 I″k 最大值、最小值和 ip（IEC 60909-0:2016）。变流器贡献按 k 倍额定电流以幅值相加，是相量和的上界 |
| 电动机起动校核 | 等效阻抗法：起动电动机换成堵转阻抗，分接头和电容器保持起动前的位置，再解一次，校核母线电压和变流器电流 |
| 静态电压稳定裕度 | 负荷倍数二分，配合内核的负荷水平延拓 |
| 判据与配置 | 每个限值和假设值都在一个配置文件里，缺键即报错，没有默认值；每份结果带输入文件的哈希和配置副本 |
| 决策 | 存活矩阵上的最少运行方式覆盖、多级排序 |
| 敏感性 | 每次只改一个假设，按影响范围分三档：只重新评判、重做短路扫描、重解潮流 |
| 结果再利用 | 不新增求解，只读已存结果：间隔包络、失效归因、过流保护可行性预筛（最小故障电流对最大负荷电流）、运行方式转换图、年网损 |
| 换求解器交叉验证 | 同一套控制、判据和扫描，把求解器换成 pandapower 重算，逐格比较判定和数值 |
| PowerFactory 移交 | 导出建模表和参考结果，写出前做五项自检；把 PowerFactory 的导出与引擎结果并排成表。只搬数据，不设容差、不下结论 |

没有做、只留了接口并且调用即报错的：序网与不对称短路、变流器电流源迭代、时序仿真。
仅由变流器供电的孤岛的短路电流内核还不能算，研究层对此不评判并记录在案，没有绕过。

## 现状

| | |
|---|---|
| 内核可用，且与 pandapower 对拍过 | 交流潮流（牛顿法、步长控制、快速解耦、延拓）、无功限值、直流潮流；三相短路的 I″k、ip、Ith（母线与支路）；MATPOWER 算例读取 |
| 研究层可用（Python，内核之上） | 场景 × 运行方式的批量扫描、OLTC 与电容器投切等控制外环、离网下垂潮流、短路扫描、电动机起动校核、静态电压稳定裕度、敏感性分析、换求解器交叉验证、PowerFactory 数据移交（见[研究层](#研究层perunit_study)） |
| 报告 | [M0](docs/reports/M0.md)、[M1](docs/reports/M1.md)、[M2](docs/reports/M2.md)、[M2S](docs/reports/M2S.md)：做了什么、怎么验证的、独立评审发现了什么、与 pandapower 的差异及原因 |
| 没有做 | 不对称短路（缺零序数据）；发电机-变压器组；开断电流 Ib 与稳态短路电流 Ik；三相不平衡潮流；内核内的控制器（自动调压、Volt-VAR；研究层有外环实现，不属于内核）；FACTS 与直流母线；时序仿真；状态估计、OPF |
| 有计划但未开始 | Rust 批量引擎（M3；批量循环目前在研究层用 Python 写，单次求解约 5 ms，尚不需要）；可解释诊断与灵敏度（M4，[ADR-0007](docs/adr/0007-signature-features.md)，原型在 `experiments/`）；发布（M5） |
| 遗留问题 | 短路计算中有七处与 pandapower 做法一致、但是否符合标准存疑（[M2S 报告](docs/reports/M2S.md#open-against-the-standard)） |

它不是签字用的工程工具：需要签字负责的计算请用 PowerFactory、ETAP 或 pandapower。它适合做的是方案比选
和预筛这类需要大量重复计算、结论再由商用软件复核的工作。它是一个 Rust 写的潮流与短路计算内核，
结果与 pandapower 逐列对拍过，差异都写了下来。

## 为什么做这个

C++ 和 Rust 的快速潮流内核都已经有了，"更快"本身不是这个项目存在的理由。它承诺的是：

- **把 pandapower 兼容性当作被测试的契约。** 每个结果都在三个层面（导纳矩阵、求解器、
  结果表）与 pandapower 的参考结果对拍；阈值是 1e-6 p.u. 和 1e-4°，内核目前在 5e-10。
  见 [ADR-0003](docs/adr/0003-conformance-strategy.md)。
- **默认构建为纯 Rust、宽松许可证。** 不依赖系统库，并且能在浏览器里运行
  （内核是一个 gzip 后 38 kB、零导入的 WebAssembly 模块）。
  见 [ADR-0002](docs/adr/0002-linear-solver.md)。
- **由编译器强制的分层。** 求解器只处理数值，连元件类型的名字都引用不到。
  见 [ADR-0001](docs/adr/0001-layered-architecture.md)。
- **在一两个开源工具薄弱的方向上做深。** 候选方向做过原型，没有继续；当时领先的两个是
  "解释潮流为什么不收敛"的诊断，以及穿透完整 pandapower 元件模型的梯度。
  见[路线图](docs/ROADMAP.md#exploration-line)。

它现在**不是** pandapower、lightsim2grid、Power Grid Model 或 RustPower 的替代品，
实际工作请继续使用它们。

## 从源码试用

```bash
git clone https://github.com/BMGBMZZZZZ/my-project perunit && cd perunit
cargo xtask check                                   # 格式、lint、测试、文档、wasm 构建
cargo run --release --example kernel -- case300     # 求解一个参考算例
```

Python（在按 `validation/requirements.lock` 安装依赖的虚拟环境中；该命令构建 wheel、
安装并对照 pandapower 运行测试）：

```bash
cargo xtask python
```

需要 Rust 1.88 及以上；仓库固定了开发所用的工具链版本。

## 目录结构

```
crates/        每层一个 crate：model、io、compile、numeric（层间契约）、solve、batch、control
python/        Python 包（pyo3 + maturin）：内核绑定 perunit，研究层 perunit_study
validation/    pandapower 参考结果的生成脚本与数据
benches/       criterion 基准，以及与其他工具的对比
experiments/   限时原型，每个都有书面结论
docs/          ARCHITECTURE.md、ROADMAP.md、adr/、reports/、study/（研究层的框架、假设与结果）
```

架构说明：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)（图表可在 GitHub 上直接渲染），
以及[可视化白板](https://claude.ai/artifact/LWUps1FaETSyG2tqoqXkb2)（可能需要登录）。

## 路线图

| | 里程碑 | 状态 |
|---|---|---|
| M0 | 地基：仓库、CI、对拍与基准框架 | 已完成（[报告](docs/reports/M0.md)） |
| M1 | 可信潮流：读入 pandapower JSON，结果与 pandapower 一致 | 已完成（[报告](docs/reports/M1.md)） |
| M2 | 真实电网：开关、电气岛、快速解耦法与直流潮流 | 已完成（[报告](docs/reports/M2.md)） |
| M2S | 三相短路电流，IEC 60909-0:2016 | 已完成（[报告](docs/reports/M2S.md)） |
| M3 | 批量引擎：时序、N-1、多场景 | 未开始；内核功能冻结，批量循环在研究层用 Python 实现 |
| — | 研究层 `perunit_study`（[ADR-0009](docs/adr/0009-study-layer.md)） | 已交付，不属于内核里程碑 |
| M4 | 签名特性：诊断、灵敏度 | 未开始 |
| M5 | 发布：PyPI、文档站、教程 | 未开始 |

详见 [docs/ROADMAP.md](docs/ROADMAP.md)。

## 参与贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)。`cargo xtask check` 必须通过。

## 许可证

以 [Apache License 2.0](LICENSE-APACHE) 或 [MIT 许可证](LICENSE-MIT) 双许可发布，任选其一。
贡献按相同条款接受。

可选的 `klu` 特性会静态链接 SuiteSparse 的 KLU（LGPL-2.1-or-later），默认关闭。
