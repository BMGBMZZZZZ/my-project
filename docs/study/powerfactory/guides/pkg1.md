# 包 1 运行方式

包 1 读取 T4 交接包的 `modes.csv` 和 `build/switch.csv`，把五种方式的全部开关位置保存到 PowerFactory 的运行场景。2026-12-10 在 PowerFactory 2024（24.0.2）上完成保存和独立进程复读。每种方式包含 5 个母联或并网开关（ElmCoup）与 26 个间隔开关（StaSwitch），共核对 155 项。[运行验收](../verification/pkg1/acceptance.json) · [逐开关导出](../../results/pf_exports/T4/pkg1_scenarios.csv)

| 运行方式 | 场景 | 合闸 | 分闸 | 并网点 | 35 kV 接地变 |
| --- | --- | ---: | ---: | --- | --- |
| T4-M19 | T4_T4-M19 | 25 | 6 | 矿区 | 均退出 |
| T4-M21 | T4_T4-M21 | 25 | 6 | 离网 | ZIG_I 投入 |
| T4-M20 | T4_T4-M20 | 25 | 6 | 新能源 | 均退出 |
| T4-M22 | T4_T4-M22 | 26 | 5 | 矿区 | 均退出 |
| T4-M23 | T4_T4-M23 | 26 | 5 | 新能源 | 均退出 |

每种方式都包含主变两侧开关，柴油机断路器按方式表保持分闸。后续研究可在包 1 工作库的副本中激活对应场景，再按断面设置出力及断路器位置。[方式交接表](../../results/pf_handover/T4/modes.csv)

## 运行

使用与 PF 安装匹配的 64 位 Python，配置独立工作库的绝对路径、交接目录、导出目录、工程和算例。起始状态为基础算例，无活动场景。Engine 连接还需要配置匹配版本的 PF Python 模块与安装目录 DLL。许可项 `scripting_and_automation` 取 `true`。下列命令从仓库根目录运行，`$pfPython` 指向配置好的解释器，`$createInterface` 指向本机接口配置。

```powershell
& $pfPython -B .\docs\study\powerfactory\scripts\pkg1_scenarios.py --interface $createInterface
```

脚本在活动电网中按类和编号唯一定位所有开关，验证 `on_off` 为场景属性后创建并激活各个场景，设置开关位并保存。切出再激活后，逐项对照活动实例属性与 `GetOperationValue(obj, "on_off", 0)` 的已保存值。对已有同名场景会校验原有内容。发现差异时停止。每次切出均复查全部基础开关位。[包 1 脚本](../scripts/pkg1_scenarios.py)

## 独立进程验收

首个 Engine 退出后，在新进程中打开同一个工作库，并将导出目录设置到新的位置。在这个目录的独立配置 `$verifyInterface` 上运行下列入口。

```powershell
& $pfPython -B .\docs\study\powerfactory\scripts\verify_pkg1.py --interface $verifyInterface
```

新进程只读取已有场景并核对 155 个开关。导出 `pkg1_scenarios.csv` 的主键为 `mode_id, switch_id`，其余列为 `scenario_name, expected_closed, actual_closed`。首进程和复读进程的两份 CSV 已逐字节核对一致。原生场景、开关路径及数据库回读见两个进程各自输出的 `pkg1_create.json` 与 `pkg1_verify.json`。许可未确认时脚本以 0 返回并写 `pkg1_SKIPPED.txt`。对象、原生回读、基础状态或行数不符时停止，需要检查该轮记录再重新验收。[持久化读回](../verification/pkg1/readback.json) · [验收摘要](../verification/pkg1/acceptance.json)
