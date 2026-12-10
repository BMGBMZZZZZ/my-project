# 包 4 · 三相与不对称短路

PowerFactory 2024（24.0.2）已实算 5,870 个故障点，全部返回 0 且本次结果有效。包含 4,968 个 IEC 60909-0:2016 原生求解与 902 个完全法单相接地求解，需求许可为 Scripting and Automation。[正式验收与最大差异](../verification/pkg4/acceptance.json)

## 运行

从含五种已验收运行场景的包 1 工作库复制一份独立副本，设置本机接口配置中的 `connect.mode=engine`、`paths.workspace`、`paths.handover`、`paths.exports` 与工程、算例名称。使用已加载相应 PF DLL 和 Python 模块路径的 64 位 Python 3.10，在仓库根目录执行。

```powershell
python -B docs/study/powerfactory/scripts/pkg4_short_circuit.py --interface <本机接口配置路径>
```

脚本读取 `modes.csv`、`contingencies.csv`、`post_actions.csv`、`sc_generator_choices.csv` 和建网参数表。故障点从 `reference/sc_max.csv` 与 `reference/sc_min.csv` 的允许母线键映射。短路电流数值取自 `ComShc`。最大与最小方式的电源接入及电动机投退分别回读。储能、光伏的 IEC 故障类型电流输入按变流器低压接入侧 kA 验证，完全法电流上限按 p.u. 验证。

## 方法及结果

- IEC 命令采用 `iec_pub=2016`、`iopt_peak=C(1)`。故障类型包括三相、两相、两相接地和单相接地，故障阻抗为零。同一次不对称故障的 Ik″ 与 ip 各自取 A/B/C 三相幅值的最大值，逐相实测值保存在验收证据中。接地故障的 3I0 来自故障母线 `m:I0x3`，单位 kA。
- 不接地的 35 kV 并网区域与 10 kV 区域增加完全法单相接地扫描。输入没有短路专用故障前 P/Q 断面，故采用额定电压 × 1.0 及原生电流迭代，方法名为 `complete_nominal_prefault`。现场 10 kV 电缆零序电容和上级电网电容缺失，实测模型电流须保留该范围。
- 每次求解独立检查返回码、`IsShcValid()` 及新警告。若消息涉及已退出故障母线和直连元件，脚本核对实际母线、全部故障边界断路器与元件清单后再次原样求解，并核对两次电流。正式批次有 100 个这样的复算点。未知警告或无效结果记为 `NA`。[逐故障获取记录](../verification/pkg4/fault_acquisitions.jsonl)
- `pkg4_sc.csv` 保留 5,870 条分机组组合结果；`pkg4_envelope.csv` 保留 5,370 个包络键。对每个母线和故障类型，最大、最小工况分别按其允许机组组合对 Ik″、ip 和 3I0 各自取极值。三相最大和最小各有 561 个有效母线键可对照。仓库虚拟环境执行 `python -m perunit_study pf-compare --exports <导出目录> --out <对照目录>`，逐列输出 PF、引擎和 PF − 引擎。引擎最小参考分别列出电压源电流和变流器幅值之和。[三相对照](../../results/pf_compare/T4/pkg4_sc_min.csv)

10 kV 最大 Ik″ 为 33.7880 kA，10 kV 的 78 个最大三相包络键有 12 个超过 31.5 kA 的设备额定值。峰值最高 79.1514 kA，距 80 kA 研究假设仅 0.8486 kA。35 kV 的 483 个三相最大包络键均低于两项限值。保护定值、动作时限和级差另行校验。[短路包络](../../results/pf_exports/T4/pkg4_envelope.csv)
