# pkg6 运行说明：静态电压稳定 PV 曲线

> **未在 PowerFactory 中运行过。** 脚本只写未测，所有类名、属性名、命令名、选项值都在 `scripts/pf_interface.json`，标“待我核对”的要你在 PowerFactory 2024 里逐项核对后再运行。

## 做什么

各方式 × 各断面：全部负荷同倍数、恒功率因数放大，导出 PV 曲线和鼻点（最大负荷倍数、临界母线）。

## 自带功能与许可

- 脚本：`scripts/pkg6_pv_curves.py`（文档字符串里写了所用的自带功能）
- 许可：`scripting_and_automation`、`transmission_network_tools`。`pf_interface.json` 的 `licence` 里对应项填 `true` 才会运行；未填或 `false` 时脚本只写出 `pkg6_SKIPPED.txt` 后退出。

## 运行前

- 包 2 跑通。
- `pf_interface.json` 里的 `paths`（交接包、导出目录）、`project`（工程名、算例名）已改成你的值。

## 运行

在 PowerFactory 2024 内置的 Python 里运行（`connect.mode = inside`），或外部 Python 以 Engine 模式运行（`connect.mode = engine`，需把 PowerFactory 的 Python 目录加入搜索路径）：

```bash
python pkg6_pv_curves.py --interface pf_interface.json
```

退出码：0 = 完成或因许可跳过；2 = 停止（打印原因和清单）。按对象名找不到元件时，缺的对象写到导出目录的 `pkg6_missing_objects.csv`，什么都不计算。

## 读入的交接包文件

- `modes.csv`
- `sections.csv`
- `build/bus.csv`

## 导出（列名见 `pf_interface.json` 的 `exports`）

- `pkg6_pv.csv`：`mode_id`, `section_id`, `step`, `load_scale`, `bus_id`, `vm_pu`
- `pkg6_nose.csv`：`mode_id`, `section_id`, `load_scale_max`, `critical_bus`

## 与引擎对照（第六部分）

无可并排的引擎结果。引擎的电压稳定裕度是“控制冻结、平衡点理想”的口径，与 PV 曲线含义不同，不放在同一张表里。

```bash
python -m perunit_study pf-compare --exports <导出目录> --out <对照输出目录>
```

对照表只列两侧数值和算术差（PF − 引擎），不设容差，不下结论。

## 预期会有的差异

- 负荷放大时电源如何跟随（平衡机承担还是按参与系数分摊）待我核对。

## 本包用到的接口项（待我核对）

公共项（连接、找对象、开关、档位等，`pf_common.py`）见 `README.md`。

| 键 | 值 | 状态 | 说明 |
| --- | --- | --- | --- |
| `attributes.result.load` | `"Load"` | 待我核对 |  |
| `attributes.result.rows` | `"GetNumberOfRows"` | 待我核对 |  |
| `attributes.result.find_column` | `"FindColumn"` | 待我核对 |  |
| `attributes.result.get_value` | `"GetValue"` | 待我核对 |  |
| `attributes.bus.vm_pu` | `"m:u"` | 待我核对 |  |
| `options.pv_curves.scale_attr` | `"iopt_scale"` | 待我核对 |  |
| `options.pv_curves.scale_all_loads` | `0` | 待我核对 | 全部负荷同倍数、恒功率因数 |
| `options.pv_curves.scale_variable` | `"c:scale"` | 待我核对 | 曲线的负荷倍数变量 |
| `commands.pv_curves` | `"ComPvcurve"` | 待我核对 | Transmission Network Tools 的 PV 曲线命令，类名把握低 |
| `attributes.command.result_object` | `"p_resvar"` | 待我核对 | 命令的结果对象（准动态、PV 曲线） |
