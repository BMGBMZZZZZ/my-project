# pkg4 运行说明：三相与不对称短路

> **未在 PowerFactory 中运行过。** 脚本只写未测，所有类名、属性名、命令名、选项值都在 `scripts/pf_interface.json`，标“待我核对”的要你在 PowerFactory 2024 里逐项核对后再运行。

## 做什么

各方式 × 各正式事故后 × 各母线：IEC 60909-0:2016（κ 方法 C）的三相、两相、两相接地、单相接地短路，最大、最小两种工况，发电机组合按 `sc_generator_choices.csv`；不接地部分的单相接地另用完全法导出接地电流。`pkg4_envelope.csv` 逐母线取各组合的最大（Ik max）或最小（Ik min）值。

## 自带功能与许可

- 脚本：`scripts/pkg4_short_circuit.py`（文档字符串里写了所用的自带功能）
- 许可：`scripting_and_automation`。`pf_interface.json` 的 `licence` 里对应项填 `true` 才会运行；未填或 `false` 时脚本只写出 `pkg4_SKIPPED.txt` 后退出。

## 运行前

- 包 1 的运行方式已建好。
- 静止发电机的短路模型按 `build/static_generator.csv` 的限流倍数（储能 1.5、光伏 1.2）设好。
- `pf_interface.json` 里的 `paths`（交接包、导出目录）、`project`（工程名、算例名）已改成你的值。

## 运行

在 PowerFactory 2024 内置的 Python 里运行（`connect.mode = inside`），或外部 Python 以 Engine 模式运行（`connect.mode = engine`，需把 PowerFactory 的 Python 目录加入搜索路径）：

```bash
python pkg4_short_circuit.py --interface pf_interface.json
```

退出码：0 = 完成或因许可跳过；2 = 停止（打印原因和清单）。按对象名找不到元件时，缺的对象写到导出目录的 `pkg4_missing_objects.csv`，什么都不计算。

## 读入的交接包文件

- `modes.csv`
- `contingencies.csv`
- `post_actions.csv`
- `sc_generator_choices.csv`
- `build/bus.csv`
- `build/static_generator.csv`

## 导出（列名见 `pf_interface.json` 的 `exports`）

- `pkg4_sc.csv`：`mode_id`, `event_id`, `bus_id`, `fault_type`, `case`, `method`, `ik_ka`, `ip_ka`, `i3i0_ka`, `generator_choice`
- `pkg4_envelope.csv`：`mode_id`, `event_id`, `bus_id`, `fault_type`, `case`, `method`, `ik_ka`, `ip_ka`, `i3i0_ka`

## 与引擎对照（第六部分）

pkg4_sc_max / pkg4_sc_min：三相、IEC 60909-2016 的包络逐母线并排 `reference/sc_max.csv`（Ik″、ip）和 `reference/sc_min.csv`（电压源部分）。其余故障类型与完全法只在 PF 导出里。

```bash
python -m perunit_study pf-compare --exports <导出目录> --out <对照输出目录>
```

对照表只列两侧数值和算术差（PF − 引擎），不设容差，不下结论。

## 预期会有的差异

- 引擎把变流器 k·In 与电压源部分按幅值相加（上界），PowerFactory 按相量叠加，差异是预期的。
- Ik min 引擎列出电压源部分和变流器部分两列，PF 的值与哪一列可比由你判断。
- 纯变流器孤岛按 Σk·In 上界判定不复现，PowerFactory 对这类岛可能给不出结果。
- 10 kV 电缆没有零序电容数据（TODO N6），不接地系统的单相接地电容电流会接近 0。

## 本包用到的接口项（待我核对）

公共项（连接、找对象、开关、档位等，`pf_common.py`）见 `README.md`。

| 键 | 值 | 状态 | 说明 |
| --- | --- | --- | --- |
| `options.short_circuit.fault_type_attr` | `"iopt_shc"` | 待我核对 |  |
| `options.short_circuit.fault_types` | `{"3psc": "3psc", "2psc": "2psc", "2pgf": "2pgf", "spgf": "spgf"}` | 待我核对 | iopt_shc 的取值 |
| `options.short_circuit.location_attr` | `"shcobj"` | 待我核对 |  |
| `options.short_circuit.result_ik_ka` | `"m:Ikss"` | 待我核对 |  |
| `options.short_circuit.result_ip_ka` | `"m:ip"` | 待我核对 |  |
| `options.short_circuit.result_3i0_ka` | `"m:I0x3"` | 待我核对 | 接地电流 3I0 |
| `commands.short_circuit` | `"ComShc"` | 待我核对 |  |
| `attributes.static_generator_sc.k_factor` | `"ikss_k"` | 待我核对 | 限流倍数 k，把握低 |
| `options.short_circuit.iec_edition_2016` | `{"iec_pub": 2}` | 待我核对 |  |
| `options.short_circuit.kappa_method_c` | `{"ipeak_meth": 2}` | 待我核对 |  |
| `options.short_circuit.method_iec` | `{"iopt_mde": 1}` | 待我核对 |  |
| `options.short_circuit.method_complete` | `{"iopt_mde": 3}` | 待我核对 |  |
| `options.short_circuit.case_max` | `{"iopt_cur": 0}` | 待我核对 |  |
| `options.short_circuit.case_min` | `{"iopt_cur": 1}` | 待我核对 |  |
