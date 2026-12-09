# TR4 T4 · PowerFactory 2024 研究包｜第二次交付报告

> 中间成果，Markdown。版本 v0.2.2（2026-12-09）。**本次更新**：第 0 节第 3、5 条，第 3 节，第 7 节问题 1，记录许可模块六项都有（`licence` 全部填 `true`）。v0.2.1 已更新第 4.1、4.3 节末与第 7 节（问题 2、3 的答复）。
> **PowerFactory 侧的全部内容（脚本 `scripts/`、接口配置、建网说明、运行说明）未在 PowerFactory 中运行过**，只写未测。交接包、自检、对照工具在引擎和 pandapower 里运行并有单元测试。

## 0 结论先行

1. 交接包已生成并通过五项自检（`docs/study/results/pf_handover/T4/`，31 个文件，`SELFCHECK.md`）。自检命令已进 CI。
2. 研究包 0–7 共 8 个脚本已写完，**都未在 PowerFactory 中运行过**。所有不能确定的类名、属性名、命令名、选项值集中在 `scripts/pf_interface.json`，标“待我核对”的共 **142 项**（附录 A）。
3. 许可模块：2026-12-09 答复六项都有，`pf_interface.json` 的 `licence` 已全部填 `true`，8 个包都不跳过。
4. 对照工具（第六部分）：包 0 对参考结果、包 2 对存活矩阵采用格子、包 4 对短路扫描、包 7 对电动机起动，只列两侧数值和算术差，不设容差、不下结论；已用假导出测试。
5. 第 7 节的 3 个问题都已答复（2026-12-09）：许可六项都有；M22、M23 参考格子回退保留；补充事故保留。

## 1 交付清单

| 部分 | 位置 | 内容 | 测试 |
| --- | --- | --- | --- |
| 二 交接包 | `docs/study/results/pf_handover/T4/` | 建网表 11 张 + 核对清单、方式表、事故表 + 事后动作表、断面表、电动机起动状态、全年逐时曲线、限值表、短路发电机组合、引擎参考结果、`manifest.json` | `test_pf_handover.py` |
| 三 建网 | `docs/study/powerfactory/BUILD_MANUAL.md` | 手工建网说明（顺序、对象名约定、难点）＋交接包 `build_checklist.csv` | 不适用 |
| 四 自检 | `python/perunit_study/pf/selfcheck.py`，`SELFCHECK.md` | 重解、回读、物理、规则、一致性五项；任一项不通过不写交接包 | `test_pf_selfcheck.py`；CI 步骤 `pf-selfcheck` |
| 五 研究包 | `docs/study/powerfactory/scripts/`、`guides/` | `pf_common.py`、`pf_interface.json`、包 0–7、每包一页运行说明 | `test_pf_scripts.py`（只做语法、格式检查） |
| 六 对照 | `python/perunit_study/pf/compare.py`，`docs/study/powerfactory/REPORT_TEMPLATE.md` | `pf-compare` 并排对照表；按第 5–8 步分节的报告模板（未填） | `test_pf_compare.py`（假导出） |

命令：

```bash
python -m perunit_study pf-handover --cases <cases 解包目录> --sections <typical-operation-section 目录> --processes 4
```

```bash
python -m perunit_study pf-selfcheck --cases <cases 解包目录> --sections <typical-operation-section 目录>
```

```bash
python -m perunit_study pf-compare --exports <PowerFactory 导出目录> --out <对照输出目录>
```

## 2 各研究包对应的自带功能与所需模块

| 包 | 内容 | PowerFactory 自带功能 | 所需许可（`licence` 键） | 运行说明 |
| --- | --- | --- | --- | --- |
| pkg0 | 模型核对：固定注入潮流 | 潮流 Load Flow（ComLdf），自动调档、自动投切关闭 | scripting_and_automation | [`guides/pkg0.md`](guides/pkg0.md) |
| pkg1 | 运行方式 | 运行方式 Operation Scenario（IntScenario） | scripting_and_automation | [`guides/pkg1.md`](guides/pkg1.md) |
| pkg2 | 带控制潮流 + 预想事故分析 | 潮流（自动调档、并联补偿投切、二次调频分摊）＋预想事故分析 Contingency Analysis（ComSimoutage、ComOutage、EvtOutage、EvtSwitch） | scripting_and_automation、contingency_analysis | [`guides/pkg2.md`](guides/pkg2.md) |
| pkg3 | 全年准动态仿真 | 准动态仿真 Quasi-Dynamic Simulation（ComStatsim）＋时间特性（ChaVecFile / ChaTime） | scripting_and_automation、quasi_dynamic_simulation | [`guides/pkg3.md`](guides/pkg3.md) |
| pkg4 | 三相与不对称短路 | 短路 Short-Circuit（ComShc），IEC 60909-0:2016、κ 方法 C；完全法；静止发电机短路模型 | scripting_and_automation | [`guides/pkg4.md`](guides/pkg4.md) |
| pkg5 | 保护动作校验 | 短路＋继电器动作时间（保护功能） | scripting_and_automation、protection_functions | [`guides/pkg5.md`](guides/pkg5.md) |
| pkg6 | 静态电压稳定 PV 曲线 | PV 曲线 PV curves calculation | scripting_and_automation、transmission_network_tools | [`guides/pkg6.md`](guides/pkg6.md) |
| pkg7 | 电动机起动 | 电动机起动 Motor Starting（静态） | scripting_and_automation、motor_starting | [`guides/pkg7.md`](guides/pkg7.md) |

Scripting and Automation（Python）是全部包的前提；PowerFactory 2024 把它列为高级功能，不在基础包内。

## 3 跳过的包

**没有跳过的包。** 2026-12-09 答复六个许可模块都有（Scripting and Automation、Contingency Analysis、Quasi-Dynamic Simulation、Protection Functions、Transmission Network Tools、Motor Starting Functions），`licence` 已全部填 `true`。许可判断保留在脚本里：某项改回 `false` 时，对应的包只写 `pkgN_SKIPPED.txt`，不连 PowerFactory。

## 4 交接包要点

### 4.1 预想事故集（回答“是不是也要做个预想事故集”）

| 集合 | 数量 | 内容 | 用在哪里 |
| --- | --- | --- | --- |
| 正式 | 11（含无事故） | cases `n1.csv`（框架 4.1）：元件 N-1 4 个（2 条站间线路、2 台主变）、母线故障 6 个（新能源站 35 kV 两段、负荷站 35 kV 两段、10 kV 两段），加无事故；事后动作按框架写成 `post_actions.csv`（257 行：方式 × 事故） | 包 2、包 4；与引擎逐格对照 |
| 补充 | 16 | 8 条集电线路 + 8 台箱变的 N-1（`SUP_OUT_*`），**框架外**，只记录不判定 | 只在包 2；引擎没有对应结果，对照表里只有 PF 一侧 |

补充集是我按“尽量全面、契合 TR4 资料和 PF 2024 功能”加的：PowerFactory 的预想事故分析本来就能对同类元件自动生成 N-1，这 16 个事故在引擎的正式事故集之外，框架没有判据，所以只导出结果，不进任何判定。**2026-12-09 答复：保留。**

### 4.2 全年逐时曲线

按 2026-12-09 的答复：第 2 步适配副本 input/p_curves.csv 的 Y0001 组；allocation.json 均分；split_motor.py 的电动机拆分（MOTOR_I = P_motor_1_kw、MOTOR_II = P_motor_2_kw）；每小时方式 = 判据表无事故首选方式（STATE G → BOTH，I → NONE）。Y0001 全年 8,760 h 的 STATE 都是 G，所以全年方式都是 T4-M19。单元测试核对：Y0001 组的各断面逐元件与对应小时一致（断面写到 6 位小数，差不超过 5e-7 MW）；每小时元件功率之和为 0（≤ 2e-6 MW，第 1 步类型曲线的写出精度）。

### 4.3 引擎参考结果（11 个格子）

| 格子 | 选取理由 | 判定 | 最小裕度 |
| --- | --- | --- | --- |
| `S001\|BOTH\|BUSFAULT_BUS_LOAD_35_I@T4-M23` | mode:T4-M23(no_passing_cell_without_contingency)；criterion:capacitor_step；event_class:母线故障 | P | 0.016321 |
| `S001\|BOTH\|BUSFAULT_BUS_LOAD_35_II@T4-M22` | mode:T4-M22(no_passing_cell_without_contingency) | P | 0.016859 |
| `S001\|NEW_ONLY\|OUT_TR_MAIN_I@T4-M23` | event_class:元件N-1 | P | 0.01659 |
| `S001\|NONE\|NONE@T4-M21` | criterion:short_circuit；criterion:peak_current | P | 0.024152 |
| `S002\|BOTH\|BUSFAULT_BUS_NEW_35_I@T4-M19` | criterion:line_loading | P | 0.017761 |
| `S002\|NONE\|BUSFAULT_BUS_LOAD_10_II@T4-M21` | criterion:trafo_loading | P | 0.024555 |
| `S002\|NONE\|BUSFAULT_BUS_LOAD_35_II@T4-M21` | criterion:source_capacity | P | 0.024319 |
| `S004\|NONE\|NONE@T4-M21` | mode:T4-M21 | P | 0.024148 |
| `S009\|BOTH\|NONE@T4-M19` | mode:T4-M19 | P | 0.017372 |
| `S012\|NEW_ONLY\|NONE@T4-M20` | mode:T4-M20；event_class:正常 | P | 0.017119 |
| `S036\|NONE\|NONE@T4-M21` | criterion:voltage | P | 0.024152 |

规则（答复 2026-12-09 的理解）：每个覆盖方式取其所用外网状态下、无事故、裕度最小的通过格子；每条有裕度的判据取采用格子中裕度最小的通过格子；每类事故取一个裕度最小的通过格子；去重后 11 个，未超过 60。**T4-M22、M23 无事故时都不通过（10 kV 母联合位、两台主变并列，Ik max 超标），只在事故后使用，所以改取它们在采用格子里裕度最小的通过格子，并标 `no_passing_cell_without_contingency`**（第 7 节问题 2）。**2026-12-09 答复：保留此回退。**

每个参考格子给出母线电压、支路潮流、电源出力、负荷、电容器、开关与档位全状态（`reference/*.csv`），另有 5 个方式 × 11 个事故状态（含无事故） × 逐母线的 Ik max / Ik min（`reference/sc_max.csv`、`sc_min.csv`）和 1,848 个采用格子的逐判据裕度（`reference/adopted_margins.csv`）。

## 5 自检结果

交接包清单 SHA-256：`7d6add4a2d9bc8ec4272535333e34f821a7c2dc1dbd451ebba3d1e66b158f7c6`

| # | 核对项 | 结果 | 统计 |
| --- | --- | --- | --- |
| 1 | 重解核对：参考格子重解后与正式成果、参考结果一致 | 通过 | `{"adopted_cells": 1848, "reference_cells": 11, "max_abs_dev": {"vm_pu": 4.9525268330796735e-09, "flow": 4.9626917686396155e-08, "margin": 4.949100018691865e-10}}` |
| 2 | 回读核对：只用交接包建网、固定注入求解，与参考结果比较 | 通过 | `{"cells": 11, "max_abs_dev": {"vm_pu": 3.1522669363681644e-07, "va_degree": 1.5500804053658612e-06, "flow": 9.619997176302242e-05}, "solver": "pandapower 3.5.6"}` |
| 3 | 物理核对：岛内功率平衡、档位在范围内、电源不超额定、平衡源与正式成果一致 | 通过 | `{"max_abs_island_residual_mw": 7.767622049405768e-06}` |
| 4 | 规则核对：开关与方式表一致、无闭锁、接地规则、事后动作符合框架、格子在现行判据下通过 | 通过 | `{"reference_cells": 11, "post_action_rows": 257, "formal_events": 11, "supplementary_events": 16}` |
| 5 | 一致性核对：引用的元件都在建网表、编号唯一、无空白、逐时步数单位符号与清单一致 | 通过 | `{"files": 30, "ids": 99, "hourly_steps": 8760}` |

回读核对用 pandapower 只凭交接包重建 11 个参考格子做固定注入潮流；它证明的是交接包自洽、能复现引擎结果，**不证明 PowerFactory 会得到相同结果**。

## 6 未在 PowerFactory 中运行过的部分

- `docs/study/powerfactory/scripts/` 下全部脚本（`pf_common.py`、包 0–7）与 `pf_interface.json` 的每一个名称和取值；
- `BUILD_MANUAL.md` 里的元件类与参数对应；
- `guides/` 下的运行步骤；
- 对照工具读入的 PowerFactory 导出：只用我构造的假导出测过，真实导出的格式以脚本实际写出为准。

在引擎 / pandapower 里运行并测试过的：交接包生成、五项自检、对照工具。

## 7 需要你确认的问题

| # | 问题 | 状态 |
| --- | --- | --- |
| 1 | 许可模块清单 | 2026-12-09 答复：六项都有，`licence` 全部填 `true` |
| 2 | T4-M22、M23 无事故时不通过，参考格子改取事故后裕度最小的通过格子（见 4.3） | 2026-12-09 答复：保留回退 |
| 3 | 补充事故 16 个：框架外、只记录不判定、只在包 2 里跑 | 2026-12-09 答复：保留 |

## 附录 A 全部“待我核对”的接口项

共 142 项，按配置分组。核对后把 `status` 改成“已核对”（测试只接受这两个值）。

### connect（2 项）

| 键 | 值 | 说明 |
| --- | --- | --- |
| `connect.mode` | `"inside"` | inside = 在 PowerFactory 内运行（powerfactory.GetApplication()）；engine = 外部 Python 以 Engine 模式（powerfactory.GetApplicationExt()） |
| `connect.module` | `"powerfactory"` |  |

### classes（21 项）

| 键 | 值 | 说明 |
| --- | --- | --- |
| `classes.bus` | `"ElmTerm"` |  |
| `classes.line` | `"ElmLne"` |  |
| `classes.transformer` | `"ElmTr2"` |  |
| `classes.static_generator` | `"ElmGenstat"` |  |
| `classes.synchronous_machine` | `"ElmSym"` |  |
| `classes.external_grid` | `"ElmXnet"` |  |
| `classes.load` | `"ElmLod"` |  |
| `classes.motor` | `"ElmAsm"` | 异步电动机；若按负荷建模则改为 ElmLod |
| `classes.shunt` | `"ElmShnt"` |  |
| `classes.earthing_transformer` | `"ElmZig"` | Z 型接地变；也可能需用 ElmTr2 加中性点电阻或 ElmNec（官方 FAQ：NEC/NER 为无类型元件） |
| `classes.switch_bus_bus` | `"ElmCoup"` |  |
| `classes.switch_cubicle` | `"StaSwitch"` | 元件开关若建为间隔内开关 |
| `classes.relay` | `"ElmRelay"` |  |
| `classes.scenario` | `"IntScenario"` |  |
| `classes.scenario_folder` | `"IntFolder"` |  |
| `classes.time_characteristic` | `"ChaTime"` |  |
| `classes.characteristic_file` | `"ChaVecFile"` | 读外部 CSV 的特性；官方 FAQ 写的是 ChaTime 可读外部文件 |
| `classes.contingency` | `"ComOutage"` |  |
| `classes.event_outage` | `"EvtOutage"` |  |
| `classes.event_switch` | `"EvtSwitch"` |  |
| `classes.result` | `"ElmRes"` |  |

### commands（8 项）

| 键 | 值 | 说明 |
| --- | --- | --- |
| `commands.load_flow` | `"ComLdf"` |  |
| `commands.short_circuit` | `"ComShc"` |  |
| `commands.contingency_analysis` | `"ComSimoutage"` |  |
| `commands.quasi_dynamic` | `"ComStatsim"` |  |
| `commands.result_export` | `"ComRes"` |  |
| `commands.pv_curves` | `"ComPvcurve"` | Transmission Network Tools 的 PV 曲线命令，类名把握低 |
| `commands.motor_starting` | `"ComMot"` | Motor Starting Functions 的命令，类名把握低 |
| `commands.protection_audit` | `"ComProtaudit"` | 保护审核命令，类名把握低；做不到时脚本退回逐点短路 + 读继电器动作时间 |

### attributes（76 项）

| 键 | 值 | 说明 |
| --- | --- | --- |
| `attributes.common.out_of_service` | `"outserv"` |  |
| `attributes.common.name` | `"loc_name"` |  |
| `attributes.switch.closed` | `"on_off"` | 1 = 合 |
| `attributes.bus.vm_pu` | `"m:u"` |  |
| `attributes.bus.va_degree` | `"m:phiu"` |  |
| `attributes.bus.u_kv` | `"m:U"` | 线电压 kV |
| `attributes.bus.un_kv` | `"uknom"` |  |
| `attributes.line.p_from_mw` | `"m:P:bus1"` |  |
| `attributes.line.q_from_mvar` | `"m:Q:bus1"` |  |
| `attributes.line.p_to_mw` | `"m:P:bus2"` |  |
| `attributes.line.q_to_mvar` | `"m:Q:bus2"` |  |
| `attributes.line.i_from_ka` | `"m:I:bus1"` |  |
| `attributes.line.i_to_ka` | `"m:I:bus2"` |  |
| `attributes.line.loading_percent` | `"c:loading"` |  |
| `attributes.line.loss_mw` | `"c:Ploss"` | 单位可能为 kW，读后核对 |
| `attributes.transformer.p_from_mw` | `"m:P:bushv"` |  |
| `attributes.transformer.q_from_mvar` | `"m:Q:bushv"` |  |
| `attributes.transformer.p_to_mw` | `"m:P:buslv"` |  |
| `attributes.transformer.q_to_mvar` | `"m:Q:buslv"` |  |
| `attributes.transformer.i_from_ka` | `"m:I:bushv"` |  |
| `attributes.transformer.i_to_ka` | `"m:I:buslv"` |  |
| `attributes.transformer.loading_percent` | `"c:loading"` |  |
| `attributes.transformer.loss_mw` | `"c:Ploss"` | 单位可能为 kW |
| `attributes.transformer.tap_pos` | `"nntap"` |  |
| `attributes.transformer.tap_auto` | `"ntrcn"` | 自动调档开关 |
| `attributes.source.p_set_mw` | `"pgini"` |  |
| `attributes.source.q_set_mvar` | `"qgini"` |  |
| `attributes.source.p_mw` | `"m:P:bus1"` |  |
| `attributes.source.q_mvar` | `"m:Q:bus1"` |  |
| `attributes.source.reference_machine` | `"ip_ctrl"` | 1 = 参考机 |
| `attributes.source.control_mode` | `"av_mode"` | constq = 定 PQ，constv = 定电压 |
| `attributes.source.control_mode_pq` | `"constq"` |  |
| `attributes.source.control_mode_v` | `"constv"` |  |
| `attributes.source.v_setpoint_pu` | `"usetp"` |  |
| `attributes.source.angle_setpoint_degree` | `"phiini"` |  |
| `attributes.source.sn_mva` | `"sgn"` |  |
| `attributes.static_generator_sc.model` | `"iSCmode"` | 短路模型：电流源 / 电压源 |
| `attributes.static_generator_sc.k_factor` | `"ikss_k"` | 限流倍数 k，把握低 |
| `attributes.external_grid.bus_type` | `"bustp"` |  |
| `attributes.external_grid.slack` | `"SL"` |  |
| `attributes.external_grid.v_setpoint_pu` | `"usetp"` |  |
| `attributes.external_grid.angle_degree` | `"phiini"` |  |
| `attributes.external_grid.s_sc_max_mva` | `"snss"` |  |
| `attributes.external_grid.s_sc_min_mva` | `"snssmin"` |  |
| `attributes.external_grid.r_x_max` | `"rntxn"` |  |
| `attributes.external_grid.r_x_min` | `"rntxnmin"` |  |
| `attributes.external_grid.p_mw` | `"m:P:bus1"` |  |
| `attributes.external_grid.q_mvar` | `"m:Q:bus1"` |  |
| `attributes.load.p_mw` | `"plini"` |  |
| `attributes.load.q_mvar` | `"qlini"` |  |
| `attributes.load.scale` | `"scale0"` |  |
| `attributes.motor.p_mw` | `"pgini"` | 电动机按发电机惯例时为负值，按电动机惯例为正，待核对 |
| `attributes.motor.q_mvar` | `"qgini"` |  |
| `attributes.motor.p_meas_mw` | `"m:P:bus1"` |  |
| `attributes.motor.q_meas_mvar` | `"m:Q:bus1"` |  |
| `attributes.motor.i_start_ka` | `"m:I:bus1"` | 起动电流 |
| `attributes.shunt.steps` | `"ncapa"` |  |
| `attributes.shunt.max_steps` | `"ncapx"` |  |
| `attributes.shunt.q_mvar` | `"m:Q:bus1"` |  |
| `attributes.shunt.auto` | `"iswitch"` | 自动投切 |
| `attributes.relay.trip_time_s` | `"c:ttrip"` |  |
| `attributes.relay.setting_group` | `"pset"` | 定值组；也可能需通过 IntProtgroup 判断 |
| `attributes.result.load` | `"Load"` |  |
| `attributes.result.rows` | `"GetNumberOfRows"` |  |
| `attributes.result.find_column` | `"FindColumn"` |  |
| `attributes.result.get_value` | `"GetValue"` |  |
| `attributes.event.target` | `"p_target"` | 事件作用的对象 |
| `attributes.event.switch_action` | `"i_switch"` | 开关事件：1 = 合，0 = 分 |
| `attributes.characteristic.file` | `"f_name"` |  |
| `attributes.characteristic.column` | `"icol"` |  |
| `attributes.characteristic.usage` | `"usage"` |  |
| `attributes.characteristic.usage_absolute` | `2` | 取绝对值 |
| `attributes.characteristic.reference_class` | `"ChaRef"` | 把特性挂到元件参数上的引用对象 |
| `attributes.characteristic.reference_target` | `"typ_id"` |  |
| `attributes.command.result_object` | `"p_resvar"` | 命令的结果对象（准动态、PV 曲线） |
| `attributes.command.contingencies` | `"p_cont"` | 预想事故分析命令的事故集 |

### options（30 项）

| 键 | 值 | 说明 |
| --- | --- | --- |
| `options.load_flow.balanced` | `{"iopt_net": 0}` |  |
| `options.load_flow.auto_tap_off` | `{"iopt_at": 0}` |  |
| `options.load_flow.auto_tap_on` | `{"iopt_at": 1}` |  |
| `options.load_flow.auto_shunt_off` | `{"iopt_asht": 0}` |  |
| `options.load_flow.auto_shunt_on` | `{"iopt_asht": 1}` |  |
| `options.load_flow.q_limits_off` | `{"iopt_lim": 0}` |  |
| `options.load_flow.active_power_control_dispatch` | `{"iPST_at": 0}` | 按设定出力，不做二次调频 |
| `options.load_flow.active_power_control_secondary` | `{"iopt_apdist": 1}` | 离网按二次调频、参与系数 ∝ Pn；对应框架 6.1 下垂 4% 统一时的分摊 |
| `options.short_circuit.method_iec` | `{"iopt_mde": 1}` |  |
| `options.short_circuit.method_complete` | `{"iopt_mde": 3}` |  |
| `options.short_circuit.iec_edition_2016` | `{"iec_pub": 2}` |  |
| `options.short_circuit.kappa_method_c` | `{"ipeak_meth": 2}` |  |
| `options.short_circuit.case_max` | `{"iopt_cur": 0}` |  |
| `options.short_circuit.case_min` | `{"iopt_cur": 1}` |  |
| `options.short_circuit.fault_types` | `{"3psc": "3psc", "2psc": "2psc", "2pgf": "2pgf", "spgf": "spgf"}` | iopt_shc 的取值 |
| `options.short_circuit.fault_type_attr` | `"iopt_shc"` |  |
| `options.short_circuit.location_attr` | `"shcobj"` |  |
| `options.short_circuit.result_ik_ka` | `"m:Ikss"` |  |
| `options.short_circuit.result_ip_ka` | `"m:ip"` |  |
| `options.short_circuit.result_3i0_ka` | `"m:I0x3"` | 接地电流 3I0 |
| `options.quasi_dynamic.start` | `"startTime"` |  |
| `options.quasi_dynamic.end` | `"endTime"` |  |
| `options.quasi_dynamic.step` | `"stepSize"` |  |
| `options.quasi_dynamic.step_unit_hours` | `"stepUnit"` |  |
| `options.contingency.multiple_time_phases` | `{"iopt_Linear": 0}` |  |
| `options.contingency.result_object` | `"p_res"` |  |
| `options.pv_curves.scale_attr` | `"iopt_scale"` |  |
| `options.pv_curves.scale_all_loads` | `0` | 全部负荷同倍数、恒功率因数 |
| `options.pv_curves.scale_variable` | `"c:scale"` | 曲线的负荷倍数变量 |
| `options.motor_starting.motor_attr` | `"p_mot"` | 要起动的电动机 |

### folders（5 项）

| 键 | 值 | 说明 |
| --- | --- | --- |
| `folders.scenarios` | `"scen"` |  |
| `folders.study_cases` | `"study"` |  |
| `folders.characteristics` | `"chars"` |  |
| `folders.folder_class` | `"IntFolder"` |  |
| `folders.study_case_class` | `"IntCase"` |  |
