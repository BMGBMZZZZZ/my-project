"""PowerFactory build inputs for T4 loads, induction motors, shunts and NECs."""
import math




def plan(kind, row, put, meta):
    if kind == "load":
        if row["model"] != "constant_pq":
            raise ValueError("Unsupported load model " + row["model"])
        for key in ("p_fraction_a", "p_fraction_b", "p_exponent_c",
                    "q_fraction_a", "q_fraction_b", "q_exponent_c"):
            put("type", key, 0.0, "model",
                "TypLod 电压多项式中 a=b=0，c=1，余项指数=0（一般负荷技术手册 §2.4）。")
        put("element", "input_mode", "PQ", "model", "按交接包的 P、Q 输入运行点。")
        put("element", "rated_p", float(row["p_rated_mw"]), "p_rated_mw")
        put("element", "rated_q", float(row["q_rated_mvar"]), "q_rated_mvar")
        meta("cos_phi", "由给定 P、Q 决定，用 P/hypot(P,Q) 核对，避免二次写入覆盖 Q。")
        meta("importance", "负荷业务分类，保留在交接表与对应元件的映射记录。")

    elif kind == "motor":
        if row["load_flow_model"] != "pq_at_rated_cos_phi":
            raise ValueError("Unsupported motor dispatch " + row["load_flow_model"])
        put("type", "rating_input_mode", 0, "pn_mech_mw,cos_phi,efficiency_percent",
            "机械铭牌输入模式，避免电路参数反算覆盖铭牌。")
        put("type", "rating_power_basis", 1, "pn_mech_mw", "选择机械功率为独立额定功率输入。")
        put("type", "transient_model", 0, "load_flow_model,lrc_pu,r_over_x",
            "稳态/准稳态简化异步机，短路输入直接取堵转电流倍数及 R/X。")
        put("type", "voltage", float(row["vn_kv"]), "vn_kv")
        put("type", "mechanical_power_kw", 1000 * float(row["pn_mech_mw"]), "pn_mech_mw", "机械 MW × 1000 = 铭牌 kW。")
        put("type", "rated_pf", float(row["cos_phi"]), "cos_phi")
        put("type", "efficiency_pct", float(row["efficiency_percent"]), "efficiency_percent")
        meta("s_rated_mva", "PF 按机械功率、效率、功率因数派生 TypAsmo.sgn。回读该值的 kVA 除以 1000，与交接 MVA 比较。")
        put("type", "fault_lrc", float(row["lrc_pu"]), "lrc_pu",
            "简化异步机 IEC 与 Complete 短路堵转电流倍数，见电机技术手册式 52、72。")
        put("type", "fault_rx", float(row["r_over_x"]), "r_over_x",
            "短路研究基线 R/X，见电机技术手册式 53、73。")
        put("type", "starting_pf", float(row["start_cos_phi"]), "start_cos_phi",
            "电机类型堵转功率因数。包 7 使用 Complete 时应独立临时按 cosφ/sqrt(1-cosφ²) 设启动 R/X，运行后恢复短路 R/X。")
        meta("x_lr_pu", "原始 sc_reference 的堵转电抗参考（tables.motor_table），PF 简化短路以 1/lrc_pu 给 |Z| 并按 R/X 分解。")
        put("element", "motor_operation", 1, "load_flow_model")
        put("element", "power_input", 0, "load_flow_model", "按电功率输入。")
        put("element", "bus_mode", "PQ", "load_flow_model", "普通异步机 PQ 型，见电机技术手册第 2 节。")
        electric_p = float(row["p_el_rated_mw"])
        put("element", "electric_p", electric_p, "p_el_rated_mw")
        put("element", "electric_q", electric_p * math.tan(math.acos(float(row["cos_phi"]))),
            "p_el_rated_mw,cos_phi,load_flow_model", "感性吸收 Q=P_el × tan(acos(cosφ))。")

    elif kind == "shunt":
        steps = int(row["steps"])
        put("element", "shunt_type", 2, "q_rated_mvar", "纯电容器 C，本机 shtype_2。")
        put("element", "input_mode", "DES", "q_rated_mvar", "按设计参数输入。")
        put("element", "voltage", float(row["vn_kv"]), "vn_kv")
        put("element", "maximum_steps", steps, "steps")
        put("element", "rated_q_per_step", float(row["q_rated_mvar"]) / steps,
            "q_rated_mvar,steps", "总额定 Mvar ÷ 组数 = 每组额定容性 Mvar。")
        meta("control_grid,control_island", "运行方式控制规则。并网考察 PCC 功率因数，离网考察储能无功。各方式按交接包给定投切状态。")

    elif kind == "earthing_transformer":
        r0 = float(row["seq0_total_r_ohm"]) - 3 * float(row["neutral_resistance_ohm"])
        x0 = float(row["x0_ohm"])
        if not math.isclose(x0 + 3 * float(row["neutral_reactance_ohm"]),
                            float(row["seq0_total_x_ohm"]), rel_tol=0, abs_tol=1e-12):
            raise ValueError("Grounding transformer zero-sequence reactance is inconsistent")
        put("element", "voltage", float(row["vn_kv"]), "vn_kv")
        put("element", "neutral_port", 0, "neutral_resistance_ohm,neutral_reactance_ohm",
            "星点在元件内部接地，外置中性线不接。")
        put("element", "star_point", 0, "neutral_resistance_ohm,neutral_reactance_ohm",
            "ignd=0 为接地，用户确认 ElmNec 零序等效模型。")
        put("element", "neutral_r", float(row["neutral_resistance_ohm"]), "neutral_resistance_ohm")
        put("element", "neutral_x", float(row["neutral_reactance_ohm"]), "neutral_reactance_ohm")
        put("element", "internal_r0", r0, "seq0_total_r_ohm,neutral_resistance_ohm",
            "零序内部电阻 = 总零序电阻 − 3 × 中性点电阻。")
        put("element", "internal_x0", x0, "x0_ohm,seq0_total_x_ohm,neutral_reactance_ohm",
            "元件内部零序电抗；与 3 × 中性点电抗串联。")
        meta("interlock_grid,interlock_island", "场景联锁由方式包设置开关，并网全退、离网每岛投一台；初始位置由 switch.csv 给出。")
    else:
        raise ValueError("Unsupported object table " + kind)

