# pkg6 运行说明：静态电压稳定 PV 曲线

> 2026-12-10，PowerFactory 24.0.2 的原生平衡 PV 曲线已执行 174 个基态。见[逐工况回读](../verification/pkg6/cell_readback.csv)。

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



## 实测口径

5 个方式与 42 个断面中共有 174 个有供电条件的组合，包含外网可用时主动离网的 M21。每个组合先求受控潮流，冻结分接头、电容档位与非参考电源 P/Q，再由同一参考源承担新增负荷。冻结前后站内电压最大差为 8.09e-06 p.u.。原生 PV 曲线等比例放大四组普通负荷和两台电动机，6 条站内母线共取得 39,816 个电压值。

详细的接口值和工况状态分别见 [pf_interface.json](../scripts/pf_interface.json) 和 [验收记录](../verification/pkg6/acceptance.json)。
