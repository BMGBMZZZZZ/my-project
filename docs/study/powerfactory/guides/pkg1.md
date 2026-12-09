# pkg1 运行说明：运行方式

> **未在 PowerFactory 中运行过。** 脚本只写未测，所有类名、属性名、命令名、选项值都在 `scripts/pf_interface.json`，标“待我核对”的要你在 PowerFactory 2024 里逐项核对后再运行。

## 做什么

把 `modes.csv` 的 5 个方式（T4-M19、M21、M20、M22、M23）各建成一个运行方式（Operation Scenario），含接地变开关、主变两侧开关；保存后回读开关位并导出，供核对。

## 自带功能与许可

- 脚本：`scripts/pkg1_scenarios.py`（文档字符串里写了所用的自带功能）
- 许可：`scripting_and_automation`。`pf_interface.json` 的 `licence` 里对应项填 `true` 才会运行；未填或 `false` 时脚本只写出 `pkg1_SKIPPED.txt` 后退出。

## 运行前

- 包 0 的结果已看过，模型一致。
- `pf_interface.json` 里的 `paths`（交接包、导出目录）、`project`（工程名、算例名）已改成你的值。

## 运行

在 PowerFactory 2024 内置的 Python 里运行（`connect.mode = inside`），或外部 Python 以 Engine 模式运行（`connect.mode = engine`，需把 PowerFactory 的 Python 目录加入搜索路径）：

```bash
python pkg1_scenarios.py --interface pf_interface.json
```

退出码：0 = 完成或因许可跳过；2 = 停止（打印原因和清单）。按对象名找不到元件时，缺的对象写到导出目录的 `pkg1_missing_objects.csv`，什么都不计算。

## 读入的交接包文件

- `modes.csv`
- `build/switch.csv`

## 导出（列名见 `pf_interface.json` 的 `exports`）

- `pkg1_scenarios.csv`：`mode_id`, `scenario_name`, `switch_id`, `expected_closed`, `actual_closed`

## 与引擎对照（第六部分）

无引擎侧对应结果；`pkg1_scenarios.csv` 自带 `expected_closed` 与 `actual_closed` 两列，直接看。

```bash
python -m perunit_study pf-compare --exports <导出目录> --out <对照输出目录>
```

对照表只列两侧数值和算术差（PF − 引擎），不设容差，不下结论。

## 预期会有的差异

- 开关位是否作为运行方式数据保存（`classes.scenario`）待我核对；若不是，需改用 Variation，脚本要改。
- 发电机断路器在方式里一律断开，由包 2–包 7 按断面出力合上。

## 本包用到的接口项（待我核对）

公共项（连接、找对象、开关、档位等，`pf_common.py`）见 `README.md`。

| 键 | 值 | 状态 | 说明 |
| --- | --- | --- | --- |
| `classes.scenario` | `"IntScenario"` | 待我核对 |  |
| `folders.scenarios` | `"scen"` | 待我核对 |  |
| `project.scenario_prefix` | （分组） | — | |
