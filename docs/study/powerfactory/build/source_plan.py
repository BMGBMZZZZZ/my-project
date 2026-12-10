"""T4 source inputs. Interface strings are registered and checked before use."""
from math import isfinite, sqrt



def primary_bias(row, put):
    droop = float(row["droop_percent"]) / 100
    frequency = float(row.get("_frequency_hz", 50))  # T4 manifest.bases.frequency_hz
    mw_per_hz = float(row["p_max_mw"]) / (frequency * droop)
    put("element", "primary_frequency_bias", mw_per_hz, "droop_percent,p_max_mw",
        "Kpf=额定有功/(额定频率×下垂率)，T4 基准 50 Hz，单位 MW/Hz；二次分配方式另配参与权重。")


def plan(kind, row, put, meta):
    if kind == "external_grid":
        put("element", "role", "SL", "vm_pu,va_degree", "并网等值外网为平衡节点，其投退取决于并网点开关。")
        for field, column in (("voltage_setpoint", "vm_pu"), ("angle_setpoint", "va_degree"),
                              ("sc_power_max", "s_sc_max_mva"), ("sc_power_min", "s_sc_min_mva"),
                              ("c_max", "c_max"), ("c_min", "c_min")):
            put("element", field, float(row[column]), column)
        for field, column in (("rx_max", "x_over_r_max"), ("rx_min", "x_over_r_min")):
            put("element", field, 1 / float(row[column]), column, "R/X = 1/(X/R)")
        if row["zero_sequence"] != "open":
            raise ValueError("Unsupported external-grid neutral: " + row["zero_sequence"])
        put("element", "neutral_terminal", 0, "zero_sequence", "无外接 N 导体；零序开路由星点绝缘设置实现。")
        put("element", "earthing", 2, "zero_sequence",
            "ElmXnet 技术手册 §3.5，星点设置 isolated，零序接地支路断开。")
        meta("pcc_bus,pcc_switch", "由 switch.csv 的并网点母线间开关及两端母线实现，拓扑逐端核对。")
        return
    if kind == "synchronous_machine":
        for field, column in (("rated_mva", "sn_mva"), ("rated_kv", "vn_kv"),
                              ("rated_pf", "cos_phi"), ("xd_subtransient", "xdss_pu"),
                              ("stator_resistance", "rdss_pu"), ("xd_transient", "xd_transient_pu"),
                              ("zero_reactance", "x0_pu")):
            put("type", field, float(row[column]), column,
                "阻抗采用机组自身额定电压及容量基准。" if column.endswith("_pu") else "")
        put("type", "use_saturated_subtransient", 1, "xdss_pu",
            "启用 TypSym 的饱和次暂态电抗输入，使静态短路采用交接值。")
        put("type", "saturated_xd_subtransient", float(row["xdss_pu"]), "xdss_pu",
            "与 xdss 共用交接列 xdss_pu，按机组自身额定电压及容量基准录入。")
        if row["x2_pu"] == "NA":
            if row["gen_id"] not in ("GEN_A", "GEN_B"):
                raise ValueError("Negative-sequence reactance not supplied for " + row["gen_id"])
            put("type", "negative_reactance", float(row["_decisions"]["diesel_x2_pu"]["value"]), "x2_pu", "源表 NA，2026-12-10 用户补充两台机组 X₂=0.18 p.u.（自身基准）。")
        else:
            put("type", "negative_reactance", float(row["x2_pu"]), "x2_pu")
        if row["neutral_earthing"] != "isolated":
            raise ValueError("Unspecified synchronous-machine connection")
        put("element", "neutral_terminal", 0, "neutral_earthing", "无外接中性线。")
        put("element", "earthing", 2, "neutral_earthing", "内部星点绝缘。")
        meta("neutral_resistance_ohm_source", "交接表保留源设备 15 Ω；本研究按同表 neutral_earthing=isolated 断开中性点。")
        put("element", "voltage_setpoint", float(row["vm_setpoint_pu"]), "vm_setpoint_pu")
        for field, column in (("p_max", "p_max_mw"), ("p_min", "p_min_mw")):
            put("element", field, float(row[column]), column)
        primary_bias(row, put)
        meta("island_role,parallel_operation", "运行方式约束；无储能时柴油机可作参考，两台柴油机禁止并列，由场景及机组组合实现。")
        return
    if kind != "static_generator":
        return
    sn = float(row["sn_mva"])
    put("element", "rated_mva", sn, "sn_mva")
    put("element", "rated_pf", float(row["cos_phi_default"]), "cos_phi_default", "交接包的默认功率因数，作为额定功率换算基准。")
    for field, column in (("p_max", "p_max_mw"), ("p_min", "p_min_mw")):
        put("element", field, float(row[column]), column)
    for field, column in (("q_min", "q_min_mvar"), ("q_max", "q_max_mvar")):
        put("element", field, float(row[column])/sn, column+",sn_mva",
            "无功能力上下限 q_min/q_max 单位 p.u.，以额定 MVA 为基准。")
    if row["sc_model"] != "current_source_k_times_in":
        raise ValueError("Unrecognised converter fault model " + row["sc_model"])
    put("element", "sc_model", 3, "sc_model", "全尺寸变流器，IEC 60909:2016 按故障类型使用电流源。")
    put("element", "use_hv_rating", 0, "bus,sc_model", "在变流器接入母线按低压侧电流录入，保留显式箱式变压器。")
    k_pu = float(row["k_sc_pu"]) * float(row["sc_contribution_factor"])
    put("element", "current_limit", k_pu, "k_sc_pu,sc_contribution_factor", "完全法单位 p.u.；记录限幅上界。")
    voltage = float(row["_bus_vn_kv"])
    current = k_pu * sn / (sqrt(3)*voltage)
    for field in ("sc_3phase", "sc_2phase", "sc_1phase"):
        put("element", field, current, "k_sc_pu,sc_contribution_factor,sn_mva,bus",
            "IEC 初始电流 kA = k_sc_pu × sc_contribution_factor × Sn_MVA /(√3 × bus.csv.vn_kv)。")
    decision = row["_decisions"]["converter_voltage_support_gain"]
    gain = float(decision["value"] if isinstance(decision, dict) else decision)
    if not isfinite(gain) or gain <= 0:
        raise ValueError("Complete-method voltage support gain must be positive and finite")
    put("element", "current_dip_gain", gain, "sc_model",
        "研究假设（2026-12-10 用户授权补全）：取配置 build_decisions.converter_voltage_support_gain。"
        "PF 24.0.2 新建 ElmGenstat 的 Kfactor=2。手册 §4.2.4–4.2.5 全尺寸变流器完全法采用"
        " ΔI/In=min(K×Δu,imax)（无附加死区时）。K 仅是无量纲电压跌落斜率；未按厂家曲线标定。")
    meta("sc_duration_s", "短路电流持续时间为资料参数；本次静态初始短路输入不指定时间过程。")
    meta("sc_x_over_r", "交接资料的来源 X/R。所选 IEC 全尺寸变流器为理想电流源，不能把该值填入双馈机型的阻抗。")
    meta("sc_min_voltage_pu", "低电压资料值。本研究未启用低电压闭锁，光伏门槛为穿越起点。")
    meta("kind", "储能或光伏分组，供容量清单、运行方式和约束核对。")
    if row["droop_percent"] != "NA":
        primary_bias(row, put)
    else:
        meta("droop_percent", "交接表 NA，光伏采用 PQ 方式。")
    meta("island_role,island_voltage_target_pu,island_q_sharing,grid_q_control",
         "方式相关；离网储能稳定所在 35 kV 段目标并按额定容量分担 Q，并网补偿 PCC，光伏恒功率因数。在包 1/2 对应控制器与运行方式实施。")
    meta("efficiency_percent,dc_side", "交接包给出 DC/AC 效率；本研究仅建交流侧静止发电机，执行交流侧功率输入。")

