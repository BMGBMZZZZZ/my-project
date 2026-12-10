# 包 0 运行说明 · 固定注入潮流

本包用引擎交接的开关、分接档位、电容级数和 P/Q 重放参考工况，核对 PowerFactory 网络的正序潮流。2026-12-10 已在 PowerFactory 2024（24.0.2）对 TR4 T4 的 11 个参考工况完成实算和四表对照。[包 0 验证记录](../PKG0_VERIFICATION.md)

## 准备与运行

1. 使用与 PF 安装匹配的 64 位 Python。本次采用 CPython 3.10、PowerFactory Engine 和已验收的 `TR4_T4` / `TR4_T4_base` 工作库副本。[第 2 步建网验收](../BUILD_VERIFICATION.md)
2. 复制接口配置到本机，填入 T4 交接目录、单独的导出目录及工程和算例名称。Engine 模式需要 `paths.workspace` 指向已复制的工作库绝对路径，并确保这个解释器可加载此版本的 `powerfactory` 模块和安装目录 DLL。内置 Python 使用 `connect.mode = inside`。[接口配置](../scripts/pf_interface.json)
3. 确认 `licence.scripting_and_automation` 为 `true` 后执行脚本。授权项缺失时，脚本会写入 `pkg0_SKIPPED.txt` 并退出。若已在运行场景内，脚本会提示先回到基础算例。下例从仓库根目录运行，`$pfPython` 为匹配 PF 的解释器，`$localInterface` 为本机配置路径。

```powershell
& $pfPython -B .\docs\study\powerfactory\scripts\pkg0_model_check.py --interface $localInterface
```

脚本按类别和编号在活动 T4 电网中定位对象，缺失或重名的条目写入 `pkg0_missing_objects.csv`。每个工况应用输入、最终回读、执行 `ComLdf`、提取结果，再恢复输入。退出码 2 表示主动停止。运行完成与许可跳过均可返回 0，因此收敛情况应查看 `pkg0_run.json` 的实际工况、`rc`、`valid`、输出条数和恢复记录。[运行脚本](../scripts/pkg0_model_check.py)

## 工况输入

从 `build/*.csv` 取得对象编号、类别和电源接线，从 `reference/cells.csv` 取得工况，从 `reference/state.csv` 取得开关、档位和电容级数。`contingencies.csv` 指定事故停运的母线。工况的 `reference/branch.csv`、`source.csv`、`load.csv`、`bus.csv`、`shunt.csv` 提供支路状态、电源角色和给定、负荷、参考母线电压及投运补偿设备。[T4 交接包](../../results/pf_handover/T4/)

- 参考电源根据各电气岛的 `pf_role=slack` 设置，固定参考母线电压幅值和相角。外网设置 `bustp=SL`，机组使用 `ip_ctrl=1`、`av_mode=constv`。其他在运机组取 `ip_ctrl=0`、`av_mode=constq`，按 `pgini/qgini` 给定 P/Q。
- 一般负荷以 `plini/qlini` 输入吸收 P/Q。两台 `ElmAsm` 采用电动机电功率输入方式，`pgini/qgini` 的正值表示吸收。实际端口功率从 `m:P:bus1`、`m:Q:bus1` 读取。
- `ComLdf` 中 `iopt_net=0` 表示平衡正序潮流，`iopt_at=0`、`iopt_asht=0` 固定档位和电容级数，`iopt_lim=0` 关闭无功限值，`iopt_apdist=0` 保持给定有功调度。`iopt_tem=0` 使用交接表固定阻抗。交接表的线路电容按 50 Hz 从电纳换算。

## 导出字段

| 导出表 | 行键 | 数值及单位 |
| --- | --- | --- |
| `pkg0_bus.csv` | `cell_id, bus_id` | `vm_pu`（p.u.）、`va_degree`（°）、`u_kv`（kV），分别取 `m:u`、`m:phiu` 和线电压 `m:Ul` |
| `pkg0_branch.csv` | `cell_id, branch_id` | `p_from_mw, q_from_mvar, p_to_mw, q_to_mvar, i_from_ka, i_to_ka, loading_percent, loss_mw` |
| `pkg0_source.csv` | `cell_id, source_id` | `p_mw, q_mvar`，取电源端口 `m:P:bus1`、`m:Q:bus1` |
| `pkg0_summary.csv` | `cell_id` | `converged` 为收敛标志，`loss_mw` 为带电且在运支路的 `c:Ploss` 之和 |

线路以 `bus1/bus2` 为首末端，变压器以 `bushv/buslv` 为高低压端。两端的 P/Q 均保留 PF 端口方向，功率流出支路时可为负。电流实测单位为 kA，`c:loading` 为 %，`c:Ploss` 为 MW。失电母线、停运或失电支路、停运电源在 PF 导出中保留 NA。[接口核查](../INTERFACE_VERIFICATION.md)

## 使用仓库虚拟环境比较

从仓库根目录运行下列命令，把 `$exports` 设为本次成功运行的导出目录，`$compareOutput` 设为本次对照输出目录。

```powershell
& .\.venv\Scripts\python.exe -m perunit_study pf-compare --exports $exports --out $compareOutput
```

各 `diff_*` 字段为 PF 减引擎。查最大差异时，逐字段比较双方均有数的行，保留差异的符号、对应工况和全部并列对象。负载率的差值用百分点表示。旧版比较器在 `COMPARE.md` 和 `compare.json.not_run_in_pf` 输出固定的“未在 PowerFactory 中运行过”标签，实际执行状态以对应运行记录为准。[本次比较结果](../../results/pf_compare/T4/) · [运行记录](../verification/pkg0/acceptance.json)
