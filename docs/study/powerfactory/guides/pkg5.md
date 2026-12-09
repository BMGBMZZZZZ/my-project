# pkg5 运行说明：保护动作校验

> **未在 PowerFactory 中运行过。** 脚本只写未测，所有类名、属性名、命令名、选项值都在 `scripts/pf_interface.json`，标“待我核对”的要你在 PowerFactory 2024 里逐项核对后再运行。

## 做什么

保护装置和定值由你在 PowerFactory 里配置，脚本不计算定值。脚本逐方式、逐故障点、逐故障类型运行短路，读各继电器动作时间，整理成“定值组 × 方式”表。

## 自带功能与许可

- 脚本：`scripts/pkg5_protection.py`（文档字符串里写了所用的自带功能）
- 许可：`scripting_and_automation`、`protection_functions`。`pf_interface.json` 的 `licence` 里对应项填 `true` 才会运行；未填或 `false` 时脚本只写出 `pkg5_SKIPPED.txt` 后退出。

## 运行前

- 保护装置、定值组已由你配置；`classes.relay` 与定值组的切换方式待我核对。
- `pf_interface.json` 里的 `paths`（交接包、导出目录）、`project`（工程名、算例名）已改成你的值。

## 运行

在 PowerFactory 2024 内置的 Python 里运行（`connect.mode = inside`），或外部 Python 以 Engine 模式运行（`connect.mode = engine`，需把 PowerFactory 的 Python 目录加入搜索路径）：

```bash
python pkg5_protection.py --interface pf_interface.json
```

退出码：0 = 完成或因许可跳过；2 = 停止（打印原因和清单）。按对象名找不到元件时，缺的对象写到导出目录的 `pkg5_missing_objects.csv`，什么都不计算。

## 读入的交接包文件

- `modes.csv`
- `build/bus.csv`

## 导出（列名见 `pf_interface.json` 的 `exports`）

- `pkg5_trips.csv`：`mode_id`, `fault_bus`, `fault_type`, `relay_id`, `setting_group`, `trip_time_s`
- `pkg5_matrix.csv`：`setting_group`, `mode_id`, `faults`, `relay_trips`, `no_trip`, `max_trip_time_s`

## 与引擎对照（第六部分）

无引擎侧对应结果（引擎不做保护）。

```bash
python -m perunit_study pf-compare --exports <导出目录> --out <对照输出目录>
```

对照表只列两侧数值和算术差（PF − 引擎），不设容差，不下结论。

## 预期会有的差异

- 不计算定值，不判选择性、灵敏度是否合格。

## 本包用到的接口项（待我核对）

公共项（连接、找对象、开关、档位等，`pf_common.py`）见 `README.md`。

| 键 | 值 | 状态 | 说明 |
| --- | --- | --- | --- |
| `options.short_circuit.fault_type_attr` | `"iopt_shc"` | 待我核对 |  |
| `options.short_circuit.fault_types` | `{"3psc": "3psc", "2psc": "2psc", "2pgf": "2pgf", "spgf": "spgf"}` | 待我核对 | iopt_shc 的取值 |
| `options.short_circuit.location_attr` | `"shcobj"` | 待我核对 |  |
| `commands.short_circuit` | `"ComShc"` | 待我核对 |  |
| `classes.relay` | `"ElmRelay"` | 待我核对 |  |
| `attributes.relay.trip_time_s` | `"c:ttrip"` | 待我核对 |  |
| `attributes.relay.setting_group` | `"pset"` | 待我核对 | 定值组；也可能需通过 IntProtgroup 判断 |
