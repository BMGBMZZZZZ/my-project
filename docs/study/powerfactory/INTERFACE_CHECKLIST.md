# pf_interface.json “待我核对”清单

> 中间成果，Markdown。版本 v0.1（2026-12-09），首版，全文为本次新增。
> 由 `docs/study/powerfactory/scripts/pf_interface.json`（`main@a59526c`）逐项导出，共 **142 项**。**未在 PowerFactory 中运行过**：这里的类名、属性名、命令名、选项值都只依据 DIgSILENT 官方公开资料或推断。

## 用法

1. 在 PowerFactory 2024 里逐项核对“当前值”。
2. 对的：把 `pf_interface.json` 里该项的 `status` 改成 `已核对`。不对的：改 `value`，再改 `status`。测试只接受 `待我核对`、`已核对` 两种状态。
3. 本表的“核对后的值”“核对人 / 日期”两列留给你填，作为核对记录；脚本只读 `pf_interface.json`，不读本表。

不在本表里、需要你直接改成本机值的：`paths`（交接包目录、导出目录）、`project`（工程名、算例名、方式名前缀、事故文件夹、特性文件夹）。`licence` 已于 2026-12-09 全部填 `true`。`exports` 是导出列名的约定，不需要核对。

## 建议先核对（错了不报错，但结果的单位或含义会错）

| # | 键 | 风险 |
| --- | --- | --- |
| 46、54 | `attributes.line.loss_mw`、`attributes.transformer.loss_mw` | `c:Ploss` 的单位可能是 kW，不是 MW，网损会差 1000 倍 |
| 83 | `attributes.motor.p_mw` | `pgini` 的正负号取决于按发电机惯例还是电动机惯例 |
| 69 | `attributes.static_generator_sc.k_factor` | 限流倍数 k 的属性名把握低，填错则变流器短路贡献不对 |
| 29–31 | `commands.pv_curves`、`motor_starting`、`protection_audit` | 命令类名把握低，错了包 5–包 7 拿不到命令 |
| 103–105 | `attributes.characteristic.*` | 时间特性挂到元件上的方式，错了包 3 全年曲线不生效 |
| 115 | `options.load_flow.active_power_control_secondary` | 离网有功分摊方式，错了离网格子的出力分配与引擎不同 |


## connect（2 项）

| # | 键 | 当前值 | 说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 1 | `connect.mode` | `"inside"` | inside = 在 PowerFactory 内运行（powerfactory.GetApplication()）；engine = 外部 Python 以 Engine 模式（powerfactory.GetApplicationExt()） | | |
| 2 | `connect.module` | `"powerfactory"` |  | | |

## classes（21 项）

| # | 键 | 当前值 | 说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 3 | `classes.bus` | `"ElmTerm"` |  | | |
| 4 | `classes.line` | `"ElmLne"` |  | | |
| 5 | `classes.transformer` | `"ElmTr2"` |  | | |
| 6 | `classes.static_generator` | `"ElmGenstat"` |  | | |
| 7 | `classes.synchronous_machine` | `"ElmSym"` |  | | |
| 8 | `classes.external_grid` | `"ElmXnet"` |  | | |
| 9 | `classes.load` | `"ElmLod"` |  | | |
| 10 | `classes.motor` | `"ElmAsm"` | 异步电动机；若按负荷建模则改为 ElmLod | | |
| 11 | `classes.shunt` | `"ElmShnt"` |  | | |
| 12 | `classes.earthing_transformer` | `"ElmZig"` | Z 型接地变；也可能需用 ElmTr2 加中性点电阻或 ElmNec（官方 FAQ：NEC/NER 为无类型元件） | | |
| 13 | `classes.switch_bus_bus` | `"ElmCoup"` |  | | |
| 14 | `classes.switch_cubicle` | `"StaSwitch"` | 元件开关若建为间隔内开关 | | |
| 15 | `classes.relay` | `"ElmRelay"` |  | | |
| 16 | `classes.scenario` | `"IntScenario"` |  | | |
| 17 | `classes.scenario_folder` | `"IntFolder"` |  | | |
| 18 | `classes.time_characteristic` | `"ChaTime"` |  | | |
| 19 | `classes.characteristic_file` | `"ChaVecFile"` | 读外部 CSV 的特性；官方 FAQ 写的是 ChaTime 可读外部文件 | | |
| 20 | `classes.contingency` | `"ComOutage"` |  | | |
| 21 | `classes.event_outage` | `"EvtOutage"` |  | | |
| 22 | `classes.event_switch` | `"EvtSwitch"` |  | | |
| 23 | `classes.result` | `"ElmRes"` |  | | |

## commands（8 项）

| # | 键 | 当前值 | 说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 24 | `commands.load_flow` | `"ComLdf"` |  | | |
| 25 | `commands.short_circuit` | `"ComShc"` |  | | |
| 26 | `commands.contingency_analysis` | `"ComSimoutage"` |  | | |
| 27 | `commands.quasi_dynamic` | `"ComStatsim"` |  | | |
| 28 | `commands.result_export` | `"ComRes"` |  | | |
| 29 | `commands.pv_curves` | `"ComPvcurve"` | Transmission Network Tools 的 PV 曲线命令，类名把握低 | | |
| 30 | `commands.motor_starting` | `"ComMot"` | Motor Starting Functions 的命令，类名把握低 | | |
| 31 | `commands.protection_audit` | `"ComProtaudit"` | 保护审核命令，类名把握低；做不到时脚本退回逐点短路 + 读继电器动作时间 | | |

## attributes（76 项）

| # | 键 | 当前值 | 说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 32 | `attributes.common.out_of_service` | `"outserv"` |  | | |
| 33 | `attributes.common.name` | `"loc_name"` |  | | |
| 34 | `attributes.switch.closed` | `"on_off"` | 1 = 合 | | |
| 35 | `attributes.bus.vm_pu` | `"m:u"` |  | | |
| 36 | `attributes.bus.va_degree` | `"m:phiu"` |  | | |
| 37 | `attributes.bus.u_kv` | `"m:U"` | 线电压 kV | | |
| 38 | `attributes.bus.un_kv` | `"uknom"` |  | | |
| 39 | `attributes.line.p_from_mw` | `"m:P:bus1"` |  | | |
| 40 | `attributes.line.q_from_mvar` | `"m:Q:bus1"` |  | | |
| 41 | `attributes.line.p_to_mw` | `"m:P:bus2"` |  | | |
| 42 | `attributes.line.q_to_mvar` | `"m:Q:bus2"` |  | | |
| 43 | `attributes.line.i_from_ka` | `"m:I:bus1"` |  | | |
| 44 | `attributes.line.i_to_ka` | `"m:I:bus2"` |  | | |
| 45 | `attributes.line.loading_percent` | `"c:loading"` |  | | |
| 46 | `attributes.line.loss_mw` | `"c:Ploss"` | 单位可能为 kW，读后核对 | | |
| 47 | `attributes.transformer.p_from_mw` | `"m:P:bushv"` |  | | |
| 48 | `attributes.transformer.q_from_mvar` | `"m:Q:bushv"` |  | | |
| 49 | `attributes.transformer.p_to_mw` | `"m:P:buslv"` |  | | |
| 50 | `attributes.transformer.q_to_mvar` | `"m:Q:buslv"` |  | | |
| 51 | `attributes.transformer.i_from_ka` | `"m:I:bushv"` |  | | |
| 52 | `attributes.transformer.i_to_ka` | `"m:I:buslv"` |  | | |
| 53 | `attributes.transformer.loading_percent` | `"c:loading"` |  | | |
| 54 | `attributes.transformer.loss_mw` | `"c:Ploss"` | 单位可能为 kW | | |
| 55 | `attributes.transformer.tap_pos` | `"nntap"` |  | | |
| 56 | `attributes.transformer.tap_auto` | `"ntrcn"` | 自动调档开关 | | |
| 57 | `attributes.source.p_set_mw` | `"pgini"` |  | | |
| 58 | `attributes.source.q_set_mvar` | `"qgini"` |  | | |
| 59 | `attributes.source.p_mw` | `"m:P:bus1"` |  | | |
| 60 | `attributes.source.q_mvar` | `"m:Q:bus1"` |  | | |
| 61 | `attributes.source.reference_machine` | `"ip_ctrl"` | 1 = 参考机 | | |
| 62 | `attributes.source.control_mode` | `"av_mode"` | constq = 定 PQ，constv = 定电压 | | |
| 63 | `attributes.source.control_mode_pq` | `"constq"` |  | | |
| 64 | `attributes.source.control_mode_v` | `"constv"` |  | | |
| 65 | `attributes.source.v_setpoint_pu` | `"usetp"` |  | | |
| 66 | `attributes.source.angle_setpoint_degree` | `"phiini"` |  | | |
| 67 | `attributes.source.sn_mva` | `"sgn"` |  | | |
| 68 | `attributes.static_generator_sc.model` | `"iSCmode"` | 短路模型：电流源 / 电压源 | | |
| 69 | `attributes.static_generator_sc.k_factor` | `"ikss_k"` | 限流倍数 k，把握低 | | |
| 70 | `attributes.external_grid.bus_type` | `"bustp"` |  | | |
| 71 | `attributes.external_grid.slack` | `"SL"` |  | | |
| 72 | `attributes.external_grid.v_setpoint_pu` | `"usetp"` |  | | |
| 73 | `attributes.external_grid.angle_degree` | `"phiini"` |  | | |
| 74 | `attributes.external_grid.s_sc_max_mva` | `"snss"` |  | | |
| 75 | `attributes.external_grid.s_sc_min_mva` | `"snssmin"` |  | | |
| 76 | `attributes.external_grid.r_x_max` | `"rntxn"` |  | | |
| 77 | `attributes.external_grid.r_x_min` | `"rntxnmin"` |  | | |
| 78 | `attributes.external_grid.p_mw` | `"m:P:bus1"` |  | | |
| 79 | `attributes.external_grid.q_mvar` | `"m:Q:bus1"` |  | | |
| 80 | `attributes.load.p_mw` | `"plini"` |  | | |
| 81 | `attributes.load.q_mvar` | `"qlini"` |  | | |
| 82 | `attributes.load.scale` | `"scale0"` |  | | |
| 83 | `attributes.motor.p_mw` | `"pgini"` | 电动机按发电机惯例时为负值，按电动机惯例为正，待核对 | | |
| 84 | `attributes.motor.q_mvar` | `"qgini"` |  | | |
| 85 | `attributes.motor.p_meas_mw` | `"m:P:bus1"` |  | | |
| 86 | `attributes.motor.q_meas_mvar` | `"m:Q:bus1"` |  | | |
| 87 | `attributes.motor.i_start_ka` | `"m:I:bus1"` | 起动电流 | | |
| 88 | `attributes.shunt.steps` | `"ncapa"` |  | | |
| 89 | `attributes.shunt.max_steps` | `"ncapx"` |  | | |
| 90 | `attributes.shunt.q_mvar` | `"m:Q:bus1"` |  | | |
| 91 | `attributes.shunt.auto` | `"iswitch"` | 自动投切 | | |
| 92 | `attributes.relay.trip_time_s` | `"c:ttrip"` |  | | |
| 93 | `attributes.relay.setting_group` | `"pset"` | 定值组；也可能需通过 IntProtgroup 判断 | | |
| 94 | `attributes.result.load` | `"Load"` |  | | |
| 95 | `attributes.result.rows` | `"GetNumberOfRows"` |  | | |
| 96 | `attributes.result.find_column` | `"FindColumn"` |  | | |
| 97 | `attributes.result.get_value` | `"GetValue"` |  | | |
| 98 | `attributes.event.target` | `"p_target"` | 事件作用的对象 | | |
| 99 | `attributes.event.switch_action` | `"i_switch"` | 开关事件：1 = 合，0 = 分 | | |
| 100 | `attributes.characteristic.file` | `"f_name"` |  | | |
| 101 | `attributes.characteristic.column` | `"icol"` |  | | |
| 102 | `attributes.characteristic.usage` | `"usage"` |  | | |
| 103 | `attributes.characteristic.usage_absolute` | `2` | 取绝对值 | | |
| 104 | `attributes.characteristic.reference_class` | `"ChaRef"` | 把特性挂到元件参数上的引用对象 | | |
| 105 | `attributes.characteristic.reference_target` | `"typ_id"` |  | | |
| 106 | `attributes.command.result_object` | `"p_resvar"` | 命令的结果对象（准动态、PV 曲线） | | |
| 107 | `attributes.command.contingencies` | `"p_cont"` | 预想事故分析命令的事故集 | | |

## options（30 项）

| # | 键 | 当前值 | 说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 108 | `options.load_flow.balanced` | `{"iopt_net": 0}` |  | | |
| 109 | `options.load_flow.auto_tap_off` | `{"iopt_at": 0}` |  | | |
| 110 | `options.load_flow.auto_tap_on` | `{"iopt_at": 1}` |  | | |
| 111 | `options.load_flow.auto_shunt_off` | `{"iopt_asht": 0}` |  | | |
| 112 | `options.load_flow.auto_shunt_on` | `{"iopt_asht": 1}` |  | | |
| 113 | `options.load_flow.q_limits_off` | `{"iopt_lim": 0}` |  | | |
| 114 | `options.load_flow.active_power_control_dispatch` | `{"iPST_at": 0}` | 按设定出力，不做二次调频 | | |
| 115 | `options.load_flow.active_power_control_secondary` | `{"iopt_apdist": 1}` | 离网按二次调频、参与系数 ∝ Pn；对应框架 6.1 下垂 4% 统一时的分摊 | | |
| 116 | `options.short_circuit.method_iec` | `{"iopt_mde": 1}` |  | | |
| 117 | `options.short_circuit.method_complete` | `{"iopt_mde": 3}` |  | | |
| 118 | `options.short_circuit.iec_edition_2016` | `{"iec_pub": 2}` |  | | |
| 119 | `options.short_circuit.kappa_method_c` | `{"ipeak_meth": 2}` |  | | |
| 120 | `options.short_circuit.case_max` | `{"iopt_cur": 0}` |  | | |
| 121 | `options.short_circuit.case_min` | `{"iopt_cur": 1}` |  | | |
| 122 | `options.short_circuit.fault_types` | `{"3psc": "3psc", "2psc": "2psc", "2pgf": "2pgf", "spgf": "spgf"}` | iopt_shc 的取值 | | |
| 123 | `options.short_circuit.fault_type_attr` | `"iopt_shc"` |  | | |
| 124 | `options.short_circuit.location_attr` | `"shcobj"` |  | | |
| 125 | `options.short_circuit.result_ik_ka` | `"m:Ikss"` |  | | |
| 126 | `options.short_circuit.result_ip_ka` | `"m:ip"` |  | | |
| 127 | `options.short_circuit.result_3i0_ka` | `"m:I0x3"` | 接地电流 3I0 | | |
| 128 | `options.quasi_dynamic.start` | `"startTime"` |  | | |
| 129 | `options.quasi_dynamic.end` | `"endTime"` |  | | |
| 130 | `options.quasi_dynamic.step` | `"stepSize"` |  | | |
| 131 | `options.quasi_dynamic.step_unit_hours` | `"stepUnit"` |  | | |
| 132 | `options.contingency.multiple_time_phases` | `{"iopt_Linear": 0}` |  | | |
| 133 | `options.contingency.result_object` | `"p_res"` |  | | |
| 134 | `options.pv_curves.scale_attr` | `"iopt_scale"` |  | | |
| 135 | `options.pv_curves.scale_all_loads` | `0` | 全部负荷同倍数、恒功率因数 | | |
| 136 | `options.pv_curves.scale_variable` | `"c:scale"` | 曲线的负荷倍数变量 | | |
| 137 | `options.motor_starting.motor_attr` | `"p_mot"` | 要起动的电动机 | | |

## folders（5 项）

| # | 键 | 当前值 | 说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 138 | `folders.scenarios` | `"scen"` |  | | |
| 139 | `folders.study_cases` | `"study"` |  | | |
| 140 | `folders.characteristics` | `"chars"` |  | | |
| 141 | `folders.folder_class` | `"IntFolder"` |  | | |
| 142 | `folders.study_case_class` | `"IntCase"` |  | | |
