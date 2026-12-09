# pkg0 运行说明：模型校核：固定注入潮流

> **未在 PowerFactory 中运行过。** 脚本只写未测，所有类名、属性名、命令名、选项值都在 `scripts/pf_interface.json`，标“待我核对”的要你在 PowerFactory 2024 里逐项核对后再运行。

## 做什么

先确认 PowerFactory 里手工建的网与引擎的网一致，再做后面的研究。按引擎参考格子给定的开关、档位、电容器组数和各元件 P/Q 做潮流，自动调档、自动投切关闭。

## 自带功能与许可

- 脚本：`scripts/pkg0_model_check.py`（文档字符串里写了所用的自带功能）
- 许可：`scripting_and_automation`。`pf_interface.json` 的 `licence` 里对应项填 `true` 才会运行；未填或 `false` 时脚本只写出 `pkg0_SKIPPED.txt` 后退出。

## 运行前

- 按 `BUILD_MANUAL.md` 手工建网完成，`build_checklist.csv` 逐项核过。
- `pf_interface.json` 里的 `paths`（交接包、导出目录）、`project`（工程名、算例名）已改成你的值。

## 运行

在 PowerFactory 2024 内置的 Python 里运行（`connect.mode = inside`），或外部 Python 以 Engine 模式运行（`connect.mode = engine`，需把 PowerFactory 的 Python 目录加入搜索路径）：

```bash
python pkg0_model_check.py --interface pf_interface.json
```

退出码：0 = 完成或因许可跳过；2 = 停止（打印原因和清单）。按对象名找不到元件时，缺的对象写到导出目录的 `pkg0_missing_objects.csv`，什么都不计算。

## 读入的交接包文件

- `reference/cells.csv`
- `reference/state.csv`
- `reference/bus.csv`
- `reference/branch.csv`
- `reference/source.csv`
- `reference/load.csv`
- `reference/shunt.csv`
- `build/*.csv`

## 导出（列名见 `pf_interface.json` 的 `exports`）

- `pkg0_bus.csv`：`cell_id`, `bus_id`, `vm_pu`, `va_degree`, `u_kv`
- `pkg0_branch.csv`：`cell_id`, `branch_id`, `p_from_mw`, `q_from_mvar`, `p_to_mw`, `q_to_mvar`, `i_from_ka`, `i_to_ka`, `loading_percent`, `loss_mw`
- `pkg0_source.csv`：`cell_id`, `source_id`, `p_mw`, `q_mvar`
- `pkg0_summary.csv`：`cell_id`, `converged`, `loss_mw`

## 与引擎对照（第六部分）

pkg0_bus / pkg0_branch / pkg0_source / pkg0_summary：逐格子、逐母线、逐支路与 `reference/*.csv` 并排。

```bash
python -m perunit_study pf-compare --exports <导出目录> --out <对照输出目录>
```

对照表只列两侧数值和算术差（PF − 引擎），不设容差，不下结论。

## 预期会有的差异

- 离网格子里引擎的平衡源（`pf_role = slack`）在 PowerFactory 里设为平衡机或参考机，保持参考母线的电压幅值和相角；其余电源固定 P/Q。引擎调压用的替身电源残差 ≤ 1e-4 MVA（`reference/cells.csv` 的 `regulator_residual_mva`），会以同量级出现在差值里。
- 线路电容按 50 Hz 由电纳换算（`build/line.csv` 的 `assumed` 列）。

## 本包用到的接口项（待我核对）

公共项（连接、找对象、开关、档位等，`pf_common.py`）见 `README.md`。

| 键 | 值 | 状态 | 说明 |
| --- | --- | --- | --- |
| `attributes.external_grid.slack` | `"SL"` | 待我核对 |  |
| `attributes.source.control_mode_v` | `"constv"` | 待我核对 |  |
| `attributes.source.control_mode_pq` | `"constq"` | 待我核对 |  |
| `attributes.bus.vm_pu` | `"m:u"` | 待我核对 |  |
| `attributes.bus.va_degree` | `"m:phiu"` | 待我核对 |  |
| `attributes.bus.u_kv` | `"m:U"` | 待我核对 | 线电压 kV |
| `attributes.external_grid.bus_type` | `"bustp"` | 待我核对 |  |
| `attributes.external_grid.v_setpoint_pu` | `"usetp"` | 待我核对 |  |
| `attributes.external_grid.angle_degree` | `"phiini"` | 待我核对 |  |
| `attributes.source.reference_machine` | `"ip_ctrl"` | 待我核对 | 1 = 参考机 |
| `attributes.source.control_mode` | `"av_mode"` | 待我核对 | constq = 定 PQ，constv = 定电压 |
| `attributes.source.v_setpoint_pu` | `"usetp"` | 待我核对 |  |
| `attributes.source.angle_setpoint_degree` | `"phiini"` | 待我核对 |  |
| `attributes.source.p_set_mw` | `"pgini"` | 待我核对 |  |
| `attributes.source.q_set_mvar` | `"qgini"` | 待我核对 |  |
| `attributes.load.p_mw` | `"plini"` | 待我核对 |  |
| `attributes.load.q_mvar` | `"qlini"` | 待我核对 |  |
| `attributes.motor.p_mw` | `"pgini"` | 待我核对 | 电动机按发电机惯例时为负值，按电动机惯例为正，待核对 |
| `attributes.motor.q_mvar` | `"qgini"` | 待我核对 |  |
| `attributes.line.p_from_mw` | `"m:P:bus1"` | 待我核对 |  |
| `attributes.line.q_from_mvar` | `"m:Q:bus1"` | 待我核对 |  |
| `attributes.line.p_to_mw` | `"m:P:bus2"` | 待我核对 |  |
| `attributes.line.q_to_mvar` | `"m:Q:bus2"` | 待我核对 |  |
| `attributes.line.i_from_ka` | `"m:I:bus1"` | 待我核对 |  |
| `attributes.line.i_to_ka` | `"m:I:bus2"` | 待我核对 |  |
| `attributes.line.loading_percent` | `"c:loading"` | 待我核对 |  |
| `attributes.line.loss_mw` | `"c:Ploss"` | 待我核对 | 单位可能为 kW，读后核对 |
| `attributes.transformer.p_from_mw` | `"m:P:bushv"` | 待我核对 |  |
| `attributes.transformer.q_from_mvar` | `"m:Q:bushv"` | 待我核对 |  |
| `attributes.transformer.p_to_mw` | `"m:P:buslv"` | 待我核对 |  |
| `attributes.transformer.q_to_mvar` | `"m:Q:buslv"` | 待我核对 |  |
| `attributes.transformer.i_from_ka` | `"m:I:bushv"` | 待我核对 |  |
| `attributes.transformer.i_to_ka` | `"m:I:buslv"` | 待我核对 |  |
| `attributes.transformer.loading_percent` | `"c:loading"` | 待我核对 |  |
| `attributes.transformer.loss_mw` | `"c:Ploss"` | 待我核对 | 单位可能为 kW |
| `attributes.source.p_mw` | `"m:P:bus1"` | 待我核对 |  |
| `attributes.source.q_mvar` | `"m:Q:bus1"` | 待我核对 |  |
| `attributes.external_grid.p_mw` | `"m:P:bus1"` | 待我核对 |  |
| `attributes.external_grid.q_mvar` | `"m:Q:bus1"` | 待我核对 |  |
