# pkg7 运行说明：电动机起动

> **未在 PowerFactory 中运行过。** 脚本只写未测，所有类名、属性名、命令名、选项值都在 `scripts/pf_interface.json`，标“待我核对”的要你在 PowerFactory 2024 里逐项核对后再运行。

## 做什么

`motor_start_states.csv` 的 8 个起动前状态 × 该状态外网条件允许的覆盖方式，无事故：静态电动机起动，起动倍数、起动功率因数取 `build/motor.csv`；导出电动机所在母线起动前、起动中的电压和起动电流。

## 自带功能与许可

- 脚本：`scripts/pkg7_motor_start.py`（文档字符串里写了所用的自带功能）
- 许可：`scripting_and_automation`、`motor_starting`。`pf_interface.json` 的 `licence` 里对应项填 `true` 才会运行；未填或 `false` 时脚本只写出 `pkg7_SKIPPED.txt` 后退出。

## 运行前

- 包 1 的运行方式已建好。
- `pf_interface.json` 里的 `paths`（交接包、导出目录）、`project`（工程名、算例名）已改成你的值。

## 运行

在 PowerFactory 2024 内置的 Python 里运行（`connect.mode = inside`），或外部 Python 以 Engine 模式运行（`connect.mode = engine`，需把 PowerFactory 的 Python 目录加入搜索路径）：

```bash
python pkg7_motor_start.py --interface pf_interface.json
```

退出码：0 = 完成或因许可跳过；2 = 停止（打印原因和清单）。按对象名找不到元件时，缺的对象写到导出目录的 `pkg7_missing_objects.csv`，什么都不计算。

## 读入的交接包文件

- `motor_start_states.csv`
- `modes.csv`
- `build/motor.csv`
- `build/load.csv`
- `build/synchronous_machine.csv`

## 导出（列名见 `pf_interface.json` 的 `exports`）

- `pkg7_motor.csv`：`state_id`, `mode_id`, `motor_id`, `bus_id`, `vm_before_pu`, `vm_during_pu`, `i_start_ka`

## 与引擎对照（第六部分）

pkg7_motor：并排 `results/e4/T4/motor_start.csv` 的起动前、起动中电压。

```bash
python -m perunit_study pf-compare --exports <导出目录> --out <对照输出目录>
```

对照表只列两侧数值和算术差（PF − 引擎），不设容差，不下结论。

## 预期会有的差异

- 引擎起动时冻结档位、电容器（框架 6.5）；PowerFactory 静态起动的控制处理待我核对。

## 本包用到的接口项（待我核对）

公共项（连接、找对象、开关、档位等，`pf_common.py`）见 `README.md`。

| 键 | 值 | 状态 | 说明 |
| --- | --- | --- | --- |
| `options.motor_starting.motor_attr` | `"p_mot"` | 待我核对 | 要起动的电动机 |
| `commands.motor_starting` | `"ComMot"` | 待我核对 | Motor Starting Functions 的命令，类名把握低 |
| `commands.load_flow` | `"ComLdf"` | 待我核对 |  |
| `attributes.bus.vm_pu` | `"m:u"` | 待我核对 |  |
| `attributes.motor.i_start_ka` | `"m:I:bus1"` | 待我核对 | 起动电流 |
