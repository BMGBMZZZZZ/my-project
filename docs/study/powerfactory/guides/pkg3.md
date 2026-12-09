# pkg3 运行说明：全年准动态仿真

> **未在 PowerFactory 中运行过。** 脚本只写未测，所有类名、属性名、命令名、选项值都在 `scripts/pf_interface.json`，标“待我核对”的要你在 PowerFactory 2024 里逐项核对后再运行。

## 做什么

把 `hourly/element_p_y0001.csv` 作为时间特性（负荷取正值另存一份 `pkg3_hourly_input_pf.csv`），用准动态仿真跑全年 8,760 h；导出逐时电压、负载率、档位、电容器组数，以及越限时刻数、调档次数、投切次数。

## 自带功能与许可

- 脚本：`scripts/pkg3_qds.py`（文档字符串里写了所用的自带功能）
- 许可：`scripting_and_automation`、`quasi_dynamic_simulation`。`pf_interface.json` 的 `licence` 里对应项填 `true` 才会运行；未填或 `false` 时脚本只写出 `pkg3_SKIPPED.txt` 后退出。

## 运行前

- 包 2 跑通。
- Y0001 全年 STATE 只有 G，按判据表全年为 T4-M19；脚本发现逐时曲线里有一个以上的方式就停止（按方式日历切换运行方式的做法待我核对）。
- `pf_interface.json` 里的 `paths`（交接包、导出目录）、`project`（工程名、算例名）已改成你的值。

## 运行

在 PowerFactory 2024 内置的 Python 里运行（`connect.mode = inside`），或外部 Python 以 Engine 模式运行（`connect.mode = engine`，需把 PowerFactory 的 Python 目录加入搜索路径）：

```bash
python pkg3_qds.py --interface pf_interface.json
```

退出码：0 = 完成或因许可跳过；2 = 停止（打印原因和清单）。按对象名找不到元件时，缺的对象写到导出目录的 `pkg3_missing_objects.csv`，什么都不计算。

## 读入的交接包文件

- `hourly/element_p_y0001.csv`
- `modes.csv`

## 导出（列名见 `pf_interface.json` 的 `exports`）

- `pkg3_hourly_bus.csv`：`hour`, `bus_id`, `vm_pu`
- `pkg3_hourly_branch.csv`：`hour`, `branch_id`, `loading_percent`
- `pkg3_hourly_controls.csv`：`hour`, `element_id`, `quantity`, `value`
- `pkg3_summary.csv`：`item`, `element_id`, `value`, `unit`

## 与引擎对照（第六部分）

无引擎侧对应结果（引擎未做全年逐时）。

```bash
python -m perunit_study pf-compare --exports <导出目录> --out <对照输出目录>
```

对照表只列两侧数值和算术差（PF − 引擎），不设容差，不下结论。

## 预期会有的差异

- 上一时刻的档位、电容器状态是否带到下一时刻，官方资料未写，待我核对；它决定调档、投切次数的含义。

## 本包用到的接口项（待我核对）

公共项（连接、找对象、开关、档位等，`pf_common.py`）见 `README.md`。

| 键 | 值 | 状态 | 说明 |
| --- | --- | --- | --- |
| `attributes.characteristic.usage_absolute` | `2` | 待我核对 | 取绝对值 |
| `attributes.load.p_mw` | `"plini"` | 待我核对 |  |
| `attributes.motor.p_mw` | `"pgini"` | 待我核对 | 电动机按发电机惯例时为负值，按电动机惯例为正，待核对 |
| `attributes.source.p_set_mw` | `"pgini"` | 待我核对 |  |
| `attributes.characteristic.reference_class` | `"ChaRef"` | 待我核对 | 把特性挂到元件参数上的引用对象 |
| `options.quasi_dynamic.start` | `"startTime"` | 待我核对 |  |
| `options.quasi_dynamic.end` | `"endTime"` | 待我核对 |  |
| `options.quasi_dynamic.step` | `"stepSize"` | 待我核对 |  |
| `commands.quasi_dynamic` | `"ComStatsim"` | 待我核对 |  |
| `classes.characteristic_file` | `"ChaVecFile"` | 待我核对 | 读外部 CSV 的特性；官方 FAQ 写的是 ChaTime 可读外部文件 |
| `attributes.command.result_object` | `"p_resvar"` | 待我核对 | 命令的结果对象（准动态、PV 曲线） |
| `attributes.characteristic.file` | `"f_name"` | 待我核对 |  |
| `attributes.characteristic.column` | `"icol"` | 待我核对 |  |
| `attributes.characteristic.usage` | `"usage"` | 待我核对 |  |
| `project.characteristic_folder` | （分组） | — | |
| `folders.characteristics` | `"chars"` | 待我核对 |  |
| `folders.folder_class` | `"IntFolder"` | 待我核对 |  |
