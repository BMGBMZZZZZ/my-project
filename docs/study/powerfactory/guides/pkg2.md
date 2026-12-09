# pkg2 运行说明：带控制潮流 + 预想事故分析

> **未在 PowerFactory 中运行过。** 脚本只写未测，所有类名、属性名、命令名、选项值都在 `scripts/pf_interface.json`，标“待我核对”的要你在 PowerFactory 2024 里逐项核对后再运行。

## 做什么

各方式 × 42 张断面：自动调档（两台主变 OLTC）、并联电容器自动投切、离网有功按二次调频分摊；然后用预想事故分析跑 `contingencies.csv` 的 27 个事故（正式 11 + 补充 16），事后自动动作按 `post_actions.csv` 写成同一故障案例里的开关事件。导出各母线电压、支路负载率、控制状态和越限清单（限值取 `limits.csv`）。

## 自带功能与许可

- 脚本：`scripts/pkg2_contingency.py`（文档字符串里写了所用的自带功能）
- 许可：`scripting_and_automation`、`contingency_analysis`。`pf_interface.json` 的 `licence` 里对应项填 `true` 才会运行；未填或 `false` 时脚本只写出 `pkg2_SKIPPED.txt` 后退出。

## 运行前

- 包 1 的运行方式已建好。
- `pf_interface.json` 里的 `paths`（交接包、导出目录）、`project`（工程名、算例名）已改成你的值。

## 运行

在 PowerFactory 2024 内置的 Python 里运行（`connect.mode = inside`），或外部 Python 以 Engine 模式运行（`connect.mode = engine`，需把 PowerFactory 的 Python 目录加入搜索路径）：

```bash
python pkg2_contingency.py --interface pf_interface.json
```

退出码：0 = 完成或因许可跳过；2 = 停止（打印原因和清单）。按对象名找不到元件时，缺的对象写到导出目录的 `pkg2_missing_objects.csv`，什么都不计算。

## 读入的交接包文件

- `modes.csv`
- `sections.csv`
- `contingencies.csv`
- `post_actions.csv`
- `limits.csv`
- `build/bus.csv`
- `build/synchronous_machine.csv`

## 导出（列名见 `pf_interface.json` 的 `exports`）

- `pkg2_cases.csv`：`section_id`, `mode_id`, `event_id`, `converged`, `loss_mw`, `grid_p_mw`, `grid_q_mvar`
- `pkg2_bus.csv`：`section_id`, `mode_id`, `event_id`, `bus_id`, `vm_pu`
- `pkg2_branch.csv`：`section_id`, `mode_id`, `event_id`, `branch_id`, `loading_percent`
- `pkg2_controls.csv`：`section_id`, `mode_id`, `event_id`, `element_id`, `quantity`, `value`
- `pkg2_violations.csv`：`section_id`, `mode_id`, `event_id`, `element_id`, `quantity`, `value`, `limit`, `as_reported_by`

## 与引擎对照（第六部分）

pkg2_cells：存活矩阵里 1,848 个采用格子（判据表首选方式 × 42 断面）的判定码与各项裕度，并排 PowerFactory 的收敛、场站主母线最低/最高电压、线路/主变最大负载率、越限条数和清单。补充事故只在 PF 侧出现。

```bash
python -m perunit_study pf-compare --exports <导出目录> --out <对照输出目录>
```

对照表只列两侧数值和算术差（PF − 引擎），不设容差，不下结论。

## 预期会有的差异

- 电容器“最低电压母线先投”、离网枚举使储能无功最小、并网储能补 PCC 功率因数是本项目的规则，不是 PowerFactory 的控制算法，结果不同只报告差异（功能对照表 2.2）。
- 光伏按储能充满同比例限功率不复现。
- 越限清单只按 `limits.csv` 的限值列出，不做通过/不通过判定。

## 本包用到的接口项（待我核对）

公共项（连接、找对象、开关、档位等，`pf_common.py`）见 `README.md`。

| 键 | 值 | 状态 | 说明 |
| --- | --- | --- | --- |
| `options.contingency.result_object` | `"p_res"` | 待我核对 |  |
| `commands.contingency_analysis` | `"ComSimoutage"` | 待我核对 |  |
| `classes.contingency` | `"ComOutage"` | 待我核对 |  |
| `classes.event_outage` | `"EvtOutage"` | 待我核对 |  |
| `classes.event_switch` | `"EvtSwitch"` | 待我核对 |  |
| `attributes.bus.vm_pu` | `"m:u"` | 待我核对 |  |
| `attributes.event.target` | `"p_target"` | 待我核对 | 事件作用的对象 |
| `attributes.event.switch_action` | `"i_switch"` | 待我核对 | 开关事件：1 = 合，0 = 分 |
| `attributes.command.contingencies` | `"p_cont"` | 待我核对 | 预想事故分析命令的事故集 |
| `options.contingency.multiple_time_phases` | `{"iopt_Linear": 0}` | 待我核对 |  |
| `project.contingency_folder` | （分组） | — | |
| `folders.folder_class` | `"IntFolder"` | 待我核对 |  |
| `attributes.line.loading_percent` | `"c:loading"` | 待我核对 |  |
| `attributes.line.loss_mw` | `"c:Ploss"` | 待我核对 | 单位可能为 kW，读后核对 |
| `attributes.transformer.loading_percent` | `"c:loading"` | 待我核对 |  |
| `attributes.transformer.loss_mw` | `"c:Ploss"` | 待我核对 | 单位可能为 kW |
