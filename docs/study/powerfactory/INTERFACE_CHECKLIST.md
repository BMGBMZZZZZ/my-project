# PowerFactory 2024 接口核对清单

共 142 项，131 项已核对（其中 15 项修正了配置值），11 项待我核对。 核对版本为 24.0.2，日期为 2026-12-10。下表保留初版取值及说明以便复查。待核对项的原因已写入配置与报告。

[实测报告](INTERFACE_VERIFICATION.md) · [逐项证据](verification/step1_pf2024.json) · [接口配置](scripts/pf_interface.json)

## connect（2 项）

| # | 键 | 核对前的值 | 初版说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 1 | `connect.mode` | `"inside"` | inside = 在 PowerFactory 内运行（powerfactory.GetApplication()）；engine = 外部 Python 以 Engine 模式（powerfactory.GetApplicationExt()） | `"engine"` | Codex / 2026-12-10 |
| 2 | `connect.module` | `"powerfactory"` |  | `"powerfactory"` | Codex / 2026-12-10 |

## classes（21 项）

| # | 键 | 核对前的值 | 初版说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 3 | `classes.bus` | `"ElmTerm"` |  | `"ElmTerm"` | Codex / 2026-12-10 |
| 4 | `classes.line` | `"ElmLne"` |  | `"ElmLne"` | Codex / 2026-12-10 |
| 5 | `classes.transformer` | `"ElmTr2"` |  | `"ElmTr2"` | Codex / 2026-12-10 |
| 6 | `classes.static_generator` | `"ElmGenstat"` |  | `"ElmGenstat"` | Codex / 2026-12-10 |
| 7 | `classes.synchronous_machine` | `"ElmSym"` |  | `"ElmSym"` | Codex / 2026-12-10 |
| 8 | `classes.external_grid` | `"ElmXnet"` |  | `"ElmXnet"` | Codex / 2026-12-10 |
| 9 | `classes.load` | `"ElmLod"` |  | `"ElmLod"` | Codex / 2026-12-10 |
| 10 | `classes.motor` | `"ElmAsm"` | 异步电动机；若按负荷建模则改为 ElmLod | `"ElmAsm"` | Codex / 2026-12-10 |
| 11 | `classes.shunt` | `"ElmShnt"` |  | `"ElmShnt"` | Codex / 2026-12-10 |
| 12 | `classes.earthing_transformer` | `"ElmZig"` | Z 型接地变；也可能需用 ElmTr2 加中性点电阻或 ElmNec（官方 FAQ：NEC/NER 为无类型元件） | 待我核对 | Codex / 2026-12-10 |
| 13 | `classes.switch_bus_bus` | `"ElmCoup"` |  | `"ElmCoup"` | Codex / 2026-12-10 |
| 14 | `classes.switch_cubicle` | `"StaSwitch"` | 元件开关若建为间隔内开关 | `"StaSwitch"` | Codex / 2026-12-10 |
| 15 | `classes.relay` | `"ElmRelay"` |  | `"ElmRelay"` | Codex / 2026-12-10 |
| 16 | `classes.scenario` | `"IntScenario"` |  | `"IntScenario"` | Codex / 2026-12-10 |
| 17 | `classes.scenario_folder` | `"IntFolder"` |  | `"IntFolder"` | Codex / 2026-12-10 |
| 18 | `classes.time_characteristic` | `"ChaTime"` |  | `"ChaTime"` | Codex / 2026-12-10 |
| 19 | `classes.characteristic_file` | `"ChaVecFile"` | 读外部 CSV 的特性；官方 FAQ 写的是 ChaTime 可读外部文件 | `"ChaTime"` | Codex / 2026-12-10 |
| 20 | `classes.contingency` | `"ComOutage"` |  | `"ComOutage"` | Codex / 2026-12-10 |
| 21 | `classes.event_outage` | `"EvtOutage"` |  | `"EvtOutage"` | Codex / 2026-12-10 |
| 22 | `classes.event_switch` | `"EvtSwitch"` |  | `"EvtSwitch"` | Codex / 2026-12-10 |
| 23 | `classes.result` | `"ElmRes"` |  | `"ElmRes"` | Codex / 2026-12-10 |

## commands（8 项）

| # | 键 | 核对前的值 | 初版说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 24 | `commands.load_flow` | `"ComLdf"` |  | `"ComLdf"` | Codex / 2026-12-10 |
| 25 | `commands.short_circuit` | `"ComShc"` |  | `"ComShc"` | Codex / 2026-12-10 |
| 26 | `commands.contingency_analysis` | `"ComSimoutage"` |  | `"ComSimoutage"` | Codex / 2026-12-10 |
| 27 | `commands.quasi_dynamic` | `"ComStatsim"` |  | `"ComStatsim"` | Codex / 2026-12-10 |
| 28 | `commands.result_export` | `"ComRes"` |  | `"ComRes"` | Codex / 2026-12-10 |
| 29 | `commands.pv_curves` | `"ComPvcurve"` | Transmission Network Tools 的 PV 曲线命令，类名把握低 | `"ComPvcurves"` | Codex / 2026-12-10 |
| 30 | `commands.motor_starting` | `"ComMot"` | Motor Starting Functions 的命令，类名把握低 | `"ComMot"` | Codex / 2026-12-10 |
| 31 | `commands.protection_audit` | `"ComProtaudit"` | 保护审核命令，类名把握低；做不到时脚本退回逐点短路 + 读继电器动作时间 | `"ComProtaudit"` | Codex / 2026-12-10 |

## attributes（76 项）

| # | 键 | 核对前的值 | 初版说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 32 | `attributes.common.out_of_service` | `"outserv"` |  | `"outserv"` | Codex / 2026-12-10 |
| 33 | `attributes.common.name` | `"loc_name"` |  | `"loc_name"` | Codex / 2026-12-10 |
| 34 | `attributes.switch.closed` | `"on_off"` | 1 = 合 | `"on_off"` | Codex / 2026-12-10 |
| 35 | `attributes.bus.vm_pu` | `"m:u"` |  | `"m:u"` | Codex / 2026-12-10 |
| 36 | `attributes.bus.va_degree` | `"m:phiu"` |  | `"m:phiu"` | Codex / 2026-12-10 |
| 37 | `attributes.bus.u_kv` | `"m:U"` | 线电压 kV | `"m:Ul"` | Codex / 2026-12-10 |
| 38 | `attributes.bus.un_kv` | `"uknom"` |  | `"uknom"` | Codex / 2026-12-10 |
| 39 | `attributes.line.p_from_mw` | `"m:P:bus1"` |  | `"m:P:bus1"` | Codex / 2026-12-10 |
| 40 | `attributes.line.q_from_mvar` | `"m:Q:bus1"` |  | `"m:Q:bus1"` | Codex / 2026-12-10 |
| 41 | `attributes.line.p_to_mw` | `"m:P:bus2"` |  | `"m:P:bus2"` | Codex / 2026-12-10 |
| 42 | `attributes.line.q_to_mvar` | `"m:Q:bus2"` |  | `"m:Q:bus2"` | Codex / 2026-12-10 |
| 43 | `attributes.line.i_from_ka` | `"m:I:bus1"` |  | `"m:I:bus1"` | Codex / 2026-12-10 |
| 44 | `attributes.line.i_to_ka` | `"m:I:bus2"` |  | `"m:I:bus2"` | Codex / 2026-12-10 |
| 45 | `attributes.line.loading_percent` | `"c:loading"` |  | `"c:loading"` | Codex / 2026-12-10 |
| 46 | `attributes.line.loss_mw` | `"c:Ploss"` | 单位可能为 kW，读后核对 | `"c:Ploss"` | Codex / 2026-12-10 |
| 47 | `attributes.transformer.p_from_mw` | `"m:P:bushv"` |  | `"m:P:bushv"` | Codex / 2026-12-10 |
| 48 | `attributes.transformer.q_from_mvar` | `"m:Q:bushv"` |  | `"m:Q:bushv"` | Codex / 2026-12-10 |
| 49 | `attributes.transformer.p_to_mw` | `"m:P:buslv"` |  | `"m:P:buslv"` | Codex / 2026-12-10 |
| 50 | `attributes.transformer.q_to_mvar` | `"m:Q:buslv"` |  | `"m:Q:buslv"` | Codex / 2026-12-10 |
| 51 | `attributes.transformer.i_from_ka` | `"m:I:bushv"` |  | `"m:I:bushv"` | Codex / 2026-12-10 |
| 52 | `attributes.transformer.i_to_ka` | `"m:I:buslv"` |  | `"m:I:buslv"` | Codex / 2026-12-10 |
| 53 | `attributes.transformer.loading_percent` | `"c:loading"` |  | `"c:loading"` | Codex / 2026-12-10 |
| 54 | `attributes.transformer.loss_mw` | `"c:Ploss"` | 单位可能为 kW | `"c:Ploss"` | Codex / 2026-12-10 |
| 55 | `attributes.transformer.tap_pos` | `"nntap"` |  | `"nntap"` | Codex / 2026-12-10 |
| 56 | `attributes.transformer.tap_auto` | `"ntrcn"` | 自动调档开关 | `"ntrcn"` | Codex / 2026-12-10 |
| 57 | `attributes.source.p_set_mw` | `"pgini"` |  | `"pgini"` | Codex / 2026-12-10 |
| 58 | `attributes.source.q_set_mvar` | `"qgini"` |  | `"qgini"` | Codex / 2026-12-10 |
| 59 | `attributes.source.p_mw` | `"m:P:bus1"` |  | `"m:P:bus1"` | Codex / 2026-12-10 |
| 60 | `attributes.source.q_mvar` | `"m:Q:bus1"` |  | `"m:Q:bus1"` | Codex / 2026-12-10 |
| 61 | `attributes.source.reference_machine` | `"ip_ctrl"` | 1 = 参考机 | `"ip_ctrl"` | Codex / 2026-12-10 |
| 62 | `attributes.source.control_mode` | `"av_mode"` | constq = 定 PQ，constv = 定电压 | `"av_mode"` | Codex / 2026-12-10 |
| 63 | `attributes.source.control_mode_pq` | `"constq"` |  | `"constq"` | Codex / 2026-12-10 |
| 64 | `attributes.source.control_mode_v` | `"constv"` |  | `"constv"` | Codex / 2026-12-10 |
| 65 | `attributes.source.v_setpoint_pu` | `"usetp"` |  | `"usetp"` | Codex / 2026-12-10 |
| 66 | `attributes.source.angle_setpoint_degree` | `"phiini"` |  | `"phiini"` | Codex / 2026-12-10 |
| 67 | `attributes.source.sn_mva` | `"sgn"` |  | 待我核对 | Codex / 2026-12-10 |
| 68 | `attributes.static_generator_sc.model` | `"iSCmode"` | 短路模型：电流源 / 电压源 | `"iShcModel"` | Codex / 2026-12-10 |
| 69 | `attributes.static_generator_sc.k_factor` | `"ikss_k"` | 限流倍数 k，把握低 | 待我核对 | Codex / 2026-12-10 |
| 70 | `attributes.external_grid.bus_type` | `"bustp"` |  | `"bustp"` | Codex / 2026-12-10 |
| 71 | `attributes.external_grid.slack` | `"SL"` |  | `"SL"` | Codex / 2026-12-10 |
| 72 | `attributes.external_grid.v_setpoint_pu` | `"usetp"` |  | `"usetp"` | Codex / 2026-12-10 |
| 73 | `attributes.external_grid.angle_degree` | `"phiini"` |  | `"phiini"` | Codex / 2026-12-10 |
| 74 | `attributes.external_grid.s_sc_max_mva` | `"snss"` |  | `"snss"` | Codex / 2026-12-10 |
| 75 | `attributes.external_grid.s_sc_min_mva` | `"snssmin"` |  | `"snssmin"` | Codex / 2026-12-10 |
| 76 | `attributes.external_grid.r_x_max` | `"rntxn"` |  | `"rntxn"` | Codex / 2026-12-10 |
| 77 | `attributes.external_grid.r_x_min` | `"rntxnmin"` |  | `"rntxnmin"` | Codex / 2026-12-10 |
| 78 | `attributes.external_grid.p_mw` | `"m:P:bus1"` |  | `"m:P:bus1"` | Codex / 2026-12-10 |
| 79 | `attributes.external_grid.q_mvar` | `"m:Q:bus1"` |  | `"m:Q:bus1"` | Codex / 2026-12-10 |
| 80 | `attributes.load.p_mw` | `"plini"` |  | `"plini"` | Codex / 2026-12-10 |
| 81 | `attributes.load.q_mvar` | `"qlini"` |  | `"qlini"` | Codex / 2026-12-10 |
| 82 | `attributes.load.scale` | `"scale0"` |  | `"scale0"` | Codex / 2026-12-10 |
| 83 | `attributes.motor.p_mw` | `"pgini"` | 电动机按发电机惯例时为负值，按电动机惯例为正，待核对 | `"pgini"` | Codex / 2026-12-10 |
| 84 | `attributes.motor.q_mvar` | `"qgini"` |  | 待我核对 | Codex / 2026-12-10 |
| 85 | `attributes.motor.p_meas_mw` | `"m:P:bus1"` |  | `"m:P:bus1"` | Codex / 2026-12-10 |
| 86 | `attributes.motor.q_meas_mvar` | `"m:Q:bus1"` |  | `"m:Q:bus1"` | Codex / 2026-12-10 |
| 87 | `attributes.motor.i_start_ka` | `"m:I:bus1"` | 起动电流 | 待我核对 | Codex / 2026-12-10 |
| 88 | `attributes.shunt.steps` | `"ncapa"` |  | `"ncapa"` | Codex / 2026-12-10 |
| 89 | `attributes.shunt.max_steps` | `"ncapx"` |  | `"ncapx"` | Codex / 2026-12-10 |
| 90 | `attributes.shunt.q_mvar` | `"m:Q:bus1"` |  | `"m:Q:bus1"` | Codex / 2026-12-10 |
| 91 | `attributes.shunt.auto` | `"iswitch"` | 自动投切 | `"iswitch"` | Codex / 2026-12-10 |
| 92 | `attributes.relay.trip_time_s` | `"c:ttrip"` |  | 待我核对 | Codex / 2026-12-10 |
| 93 | `attributes.relay.setting_group` | `"pset"` | 定值组；也可能需通过 IntProtgroup 判断 | `"actset"` | Codex / 2026-12-10 |
| 94 | `attributes.result.load` | `"Load"` |  | `"Load"` | Codex / 2026-12-10 |
| 95 | `attributes.result.rows` | `"GetNumberOfRows"` |  | `"GetNumberOfRows"` | Codex / 2026-12-10 |
| 96 | `attributes.result.find_column` | `"FindColumn"` |  | `"FindColumn"` | Codex / 2026-12-10 |
| 97 | `attributes.result.get_value` | `"GetValue"` |  | `"GetValue"` | Codex / 2026-12-10 |
| 98 | `attributes.event.target` | `"p_target"` | 事件作用的对象 | `"p_target"` | Codex / 2026-12-10 |
| 99 | `attributes.event.switch_action` | `"i_switch"` | 开关事件：1 = 合，0 = 分 | `"i_switch"` | Codex / 2026-12-10 |
| 100 | `attributes.characteristic.file` | `"f_name"` |  | `"f_name"` | Codex / 2026-12-10 |
| 101 | `attributes.characteristic.column` | `"icol"` |  | `"datacol"` | Codex / 2026-12-10 |
| 102 | `attributes.characteristic.usage` | `"usage"` |  | `"usage"` | Codex / 2026-12-10 |
| 103 | `attributes.characteristic.usage_absolute` | `2` | 取绝对值 | `2` | Codex / 2026-12-10 |
| 104 | `attributes.characteristic.reference_class` | `"ChaRef"` | 把特性挂到元件参数上的引用对象 | `"ChaRef"` | Codex / 2026-12-10 |
| 105 | `attributes.characteristic.reference_target` | `"typ_id"` |  | `"typ_id"` | Codex / 2026-12-10 |
| 106 | `attributes.command.result_object` | `"p_resvar"` | 命令的结果对象（准动态、PV 曲线） | `"results"` | Codex / 2026-12-10 |
| 107 | `attributes.command.contingencies` | `"p_cont"` | 预想事故分析命令的事故集 | 待我核对 | Codex / 2026-12-10 |

## options（30 项）

| # | 键 | 核对前的值 | 初版说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 108 | `options.load_flow.balanced` | `{"iopt_net": 0}` |  | `{"iopt_net": 0}` | Codex / 2026-12-10 |
| 109 | `options.load_flow.auto_tap_off` | `{"iopt_at": 0}` |  | `{"iopt_at": 0}` | Codex / 2026-12-10 |
| 110 | `options.load_flow.auto_tap_on` | `{"iopt_at": 1}` |  | `{"iopt_at": 1}` | Codex / 2026-12-10 |
| 111 | `options.load_flow.auto_shunt_off` | `{"iopt_asht": 0}` |  | `{"iopt_asht": 0}` | Codex / 2026-12-10 |
| 112 | `options.load_flow.auto_shunt_on` | `{"iopt_asht": 1}` |  | `{"iopt_asht": 1}` | Codex / 2026-12-10 |
| 113 | `options.load_flow.q_limits_off` | `{"iopt_lim": 0}` |  | `{"iopt_lim": 0}` | Codex / 2026-12-10 |
| 114 | `options.load_flow.active_power_control_dispatch` | `{"iPST_at": 0}` | 按设定出力，不做二次调频 | `{"iopt_apdist": 0}` | Codex / 2026-12-10 |
| 115 | `options.load_flow.active_power_control_secondary` | `{"iopt_apdist": 1}` | 离网按二次调频、参与系数 ∝ Pn；对应框架 6.1 下垂 4% 统一时的分摊 | `{"iopt_apdist": 1}` | Codex / 2026-12-10 |
| 116 | `options.short_circuit.method_iec` | `{"iopt_mde": 1}` |  | `{"iopt_mde": 1}` | Codex / 2026-12-10 |
| 117 | `options.short_circuit.method_complete` | `{"iopt_mde": 3}` |  | `{"iopt_mde": 3}` | Codex / 2026-12-10 |
| 118 | `options.short_circuit.iec_edition_2016` | `{"iec_pub": 2}` |  | `{"iec_pub": 2016}` | Codex / 2026-12-10 |
| 119 | `options.short_circuit.kappa_method_c` | `{"ipeak_meth": 2}` |  | `{"iopt_peak": "C(1)"}` | Codex / 2026-12-10 |
| 120 | `options.short_circuit.case_max` | `{"iopt_cur": 0}` |  | `{"iopt_cur": 0}` | Codex / 2026-12-10 |
| 121 | `options.short_circuit.case_min` | `{"iopt_cur": 1}` |  | `{"iopt_cur": 1}` | Codex / 2026-12-10 |
| 122 | `options.short_circuit.fault_types` | `{"3psc": "3psc", "2psc": "2psc", "2pgf": "2pgf", "spgf": "spgf"}` | iopt_shc 的取值 | `{"3psc": "3psc", "2psc": "2psc", "2pgf": "2pgf", "spgf": "spgf"}` | Codex / 2026-12-10 |
| 123 | `options.short_circuit.fault_type_attr` | `"iopt_shc"` |  | `"iopt_shc"` | Codex / 2026-12-10 |
| 124 | `options.short_circuit.location_attr` | `"shcobj"` |  | `"shcobj"` | Codex / 2026-12-10 |
| 125 | `options.short_circuit.result_ik_ka` | `"m:Ikss"` |  | 待我核对 | Codex / 2026-12-10 |
| 126 | `options.short_circuit.result_ip_ka` | `"m:ip"` |  | 待我核对 | Codex / 2026-12-10 |
| 127 | `options.short_circuit.result_3i0_ka` | `"m:I0x3"` | 接地电流 3I0 | `"m:I0x3"` | Codex / 2026-12-10 |
| 128 | `options.quasi_dynamic.start` | `"startTime"` |  | `"startTime"` | Codex / 2026-12-10 |
| 129 | `options.quasi_dynamic.end` | `"endTime"` |  | `"endTime"` | Codex / 2026-12-10 |
| 130 | `options.quasi_dynamic.step` | `"stepSize"` |  | `"stepSize"` | Codex / 2026-12-10 |
| 131 | `options.quasi_dynamic.step_unit_hours` | `"stepUnit"` |  | `"stepUnit"` | Codex / 2026-12-10 |
| 132 | `options.contingency.multiple_time_phases` | `{"iopt_Linear": 0}` |  | `{"iopt_evts": 1}` | Codex / 2026-12-10 |
| 133 | `options.contingency.result_object` | `"p_res"` |  | `"p_rescnt"` | Codex / 2026-12-10 |
| 134 | `options.pv_curves.scale_attr` | `"iopt_scale"` |  | `"frLoads"` | Codex / 2026-12-10 |
| 135 | `options.pv_curves.scale_all_loads` | `0` | 全部负荷同倍数、恒功率因数 | 待我核对 | Codex / 2026-12-10 |
| 136 | `options.pv_curves.scale_variable` | `"c:scale"` | 曲线的负荷倍数变量 | 待我核对 | Codex / 2026-12-10 |
| 137 | `options.motor_starting.motor_attr` | `"p_mot"` | 要起动的电动机 | `"pMotor"` | Codex / 2026-12-10 |

## folders（5 项）

| # | 键 | 核对前的值 | 初版说明 | 核对后的值 | 核对人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 138 | `folders.scenarios` | `"scen"` |  | `"scen"` | Codex / 2026-12-10 |
| 139 | `folders.study_cases` | `"study"` |  | `"study"` | Codex / 2026-12-10 |
| 140 | `folders.characteristics` | `"chars"` |  | `"chars"` | Codex / 2026-12-10 |
| 141 | `folders.folder_class` | `"IntFolder"` |  | `"IntFolder"` | Codex / 2026-12-10 |
| 142 | `folders.study_case_class` | `"IntCase"` |  | `"IntCase"` | Codex / 2026-12-10 |
