# perunit（标幺）

**用 Rust 编写、可直接读取 pandapower 网络的电力系统稳态计算引擎。**
潮流（power flow）与 IEC 60909-0 短路电流；接下来是批量计算和梯度。

[English](README.md) | 简体中文

> **状态：pre-alpha。** 里程碑 M0–M2、三相短路（M2S）与不对称短路（S）已完成（见[现状](#现状)），
> 批量引擎未开始；未发布到 crates.io 或 PyPI。（项目曾于 2026-12-01 归档，2026-12-07 起继续开发。）
>
> `perunit.runpp(net)` 对 pandapower 网络做交流潮流并写回 pandapower 的结果表，覆盖开关、线路、
> 双绕组与三绕组变压器、阻抗元件、电压相关负荷、静态发电机、储能、电动机、发电机、外部电网、直流线路、
> 并联元件和 ward 等值；支持无功限值、直流潮流和快速解耦法。`perunit.calc_sc(net)` 按
> IEC 60909-0:2016 计算三相、单相接地、两相、两相接地短路电流。两者都与 pandapower 3.5.6 对拍过：
> 按 pandapower 的读法，其网络库中试过的 57 个网络有 56 个潮流结果一致（剩下一个两者都不收敛）；
> 短路电流在数百个随机网络上一致，报告中列出的差异除外：这些地方 perunit 取物理上成立的做法，
> 或标准的规定（标准正文未能取得，只以可查到的引文为据）。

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
后，pandapower 网络库 57 个网络中有 56 个的所有结果表每一列都与 pandapower 一致，最大偏差 1.3e-7（大于 1 的值按相对偏差计）
（见 [M2 报告](docs/reports/M2.md)，其中也列出了两者仍然不同的情形）。尚未建模的内容不会被悄悄忽略，
而是点名拒绝：`NetworkError: the network has elements that perunit does not model yet:
svc (1 row)`、`load[3].p_mw has no usable value`、
`line[5] has no series impedance`。潮流不收敛时，报错会说明该看哪里：

```text
PowerFlowNotConverged: the power flow did not converge within 10 Newton steps; largest mismatch
2.04e+04 p.u.; look at bus 8 first, where the mismatch stays largest (109 p.u.) with every step
controlled
```

（pandapower 的 `mv_oberrhein` 网络，母线 8 上的负荷把 MW、Mvar 填成了 kW、kvar。）报错会指出一条或两条母线。
在六个库网络里每次植入一处粗大误差，637 例点名了母线的报错中有 623 例，报出的母线之一就属于出错的元件
（[M2 报告](docs/reports/M2.md#behaviour-of-pandapower-found-in-m2)）。

短路计算用法相同：

```python
net = pn.create_cigre_network_mv()
pu.calc_sc(net, case="max", ip=True, ith=True, tk_s=0.5)   # 填充 net.res_bus_sc
```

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
批量场景下 lightsim2grid 有专门复用计算结果的类，而 perunit 目前什么都没有。
并且从几百个节点起，perunit 的默认构建比 lightsim2grid **慢**，差距来自线性求解器：
纯 Rust 的 faer 对 KLU。可选的 KLU 后端可以补上这个差距，代价是需要 C 工具链并引入
LGPL 依赖。硬件、版本、全部七个算例和复现命令见 [M0 报告](docs/reports/M0.md)。

## 现状

| | |
|---|---|
| 可用，且与 pandapower 对拍过 | 交流潮流（牛顿法、阻尼、快速解耦、延拓）、无功限值（按 pandapower 的读法对拍；默认读法下，限值不再起作用时机组恢复控压）、直流潮流；三相短路的 I″k、ip、Ith（母线与支路），含发电机-变压器组（开断电流 Ib 用手算核对，直流分量用精确暂态解核对，pandapower 没有这两项）；MATPOWER 算例读取（仅 Rust 接口） |
| 报告 | [M0](docs/reports/M0.md)、[M1](docs/reports/M1.md)、[M2](docs/reports/M2.md)、[M2S](docs/reports/M2S.md)、[S](docs/reports/S.md)、[K4](docs/reports/K4.md)：做了什么、怎么验证的、独立评审发现了什么、与 pandapower 的差异及原因 |
| 可用，与 pandapower 对拍并手算核对，另在一个 35/10 kV 网络上与 [PowerFactory](docs/reports/S.md#against-powerfactory) 对拍（[报告](docs/reports/S.md)） | 序网法不对称短路（单相接地、两相、两相接地）：变流器作正序电流源，计入双绕组与三绕组变压器的零序、接地变与中性点阻抗、不接地系统的电容电流，给出每条支路的三相电流（[路线图](docs/ROADMAP.md#kernel-line-sequence-networks-and-unbalanced-faults)） |
| 可用，与手算、pandapower 的叠加法对拍，另与 [PowerFactory](docs/reports/K4.md#compared-with) 对拍少量算例（[报告](docs/reports/K4.md)） | 从运行点出发的短路，变流器电流受限，可算仅由变流器供电的孤岛（`perunit.calc_fault`） |
| 没有做 | 接地故障：平行线路互感；`calc_sc` 中变流器的负序电流；稳态短路电流；三相不平衡潮流；控制器（自动调压、Volt-VAR）；FACTS 与直流母线；状态估计、OPF |
| 有计划但未开始 | 批量引擎（M3）；可解释诊断与灵敏度（M4，[ADR-0007](docs/adr/0007-signature-features.md)，原型在 `experiments/`）；发布（M5） |
| 遗留问题 | 手头没有 IEC 60909-0 正文；哪些做法只有他人引文、哪些连引文也没有，分别列在[三相](docs/reports/M2S.md#open-against-the-standard)和[不对称短路](docs/reports/S.md#open-against-the-standard)报告中 |
| 建在它上面的 | [研究层](docs/study/README.md)（`python/perunit_study`）：一个数据中心供电系统的存活矩阵、短路扫描与运行方式排序，并与 PowerFactory 对比 |

它不是工程工具：需要签字负责的计算请用 pandapower、PowerFactory 或 ETAP。它是一个 Rust 写的潮流与短路
计算内核，结果与 pandapower 逐列对拍过，差异都写了下来。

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
- **在一两个开源工具薄弱的方向上做深。** 做过原型后选定两个方向：
  "解释潮流为什么不收敛"的诊断，以及穿透完整 pandapower 元件模型的梯度
  （[ADR-0007](docs/adr/0007-signature-features.md)）。除上面展示的报错信息外都还没有开始做。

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
src/           门面 crate `perunit`
crates/        每层一个 crate：model、io、compile、numeric（层间契约）、solve、batch、control
python/        Python 包（pyo3 + maturin）；其上的研究层 perunit_study
tests/         从网络到结果的 Rust 测试
validation/    pandapower 参考结果的生成脚本与数据
benches/       criterion 基准，以及与其他工具的对比
examples/      可运行示例
experiments/   限时原型，每个都有书面结论
docs/          ARCHITECTURE.md、ROADMAP.md、adr/、reports/、study/
xtask/         `cargo xtask`：CI 运行的全部检查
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
| S | 序网法不对称短路 | 已完成（[报告](docs/reports/S.md)） |
| M3 | 批量引擎：时序、N-1、多场景 | 未开始 |
| M4 | 签名特性：诊断、灵敏度 | 未开始 |
| M5 | 发布：PyPI、文档站、教程 | 未开始 |

详见 [docs/ROADMAP.md](docs/ROADMAP.md)。

## 参与贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)。`cargo xtask check` 必须通过。

## 许可证

以 [Apache License 2.0](LICENSE-APACHE) 或 [MIT 许可证](LICENSE-MIT) 双许可发布，任选其一。
贡献按相同条款接受。

可选的 `klu` 特性会静态链接 SuiteSparse 的 KLU（LGPL-2.1-or-later），默认关闭。
