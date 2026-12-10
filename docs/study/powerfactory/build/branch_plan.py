"""Line, transformer and coordinated tap-control inputs from the T4 handover."""



def line(row, put, meta):
    voltage = float(row["_from_vn_kv"])
    if voltage != float(row["_to_vn_kv"]):
        raise ValueError(f"{row['line_id']} 两端额定电压不一致")
    if row["installation"] != "掩埋" or row["material"] != "铜" or not row["insulation"].startswith("XLPE"):
        raise ValueError("未核验的线路敷设、导体或绝缘类型")
    put("type", "line_family", "cab", "installation", "掩埋线路采用电缆类型")
    put("type", "rated_voltage", voltage, "from_bus,to_bus", "由两端 bus.csv 的相同额定 kV 取值")
    put("type", "frequency", 50.0, "b1_us_per_km,c_nf_per_km", "按交接表 assumed 的 50 Hz 电纳换算基准")
    put("type", "conductor_material", "Cu", "material", "铜对应 PF 铜导体类别")
    put("type", "conductor_area", float(row["conductor_mm2"]), "conductor_mm2", "类型截面积，仅作设计说明，阻抗取表列")
    put("type", "insulation_family", 1, "insulation", "PF 绝缘材料 XLPE；完整屏蔽及绝缘型号保留在交接表")
    put("element", "air_installation", 0, "installation", "掩埋对应 Ground")
    put("element", "operating_temperature", float(row["operating_temperature_c"]), "operating_temperature_c", "摄氏度；仅登记工作温度，不据此重算交接阻抗")
    put("type", "end_temperature", float(row["sc_end_temperature_c"]), "sc_end_temperature_c")
    put("type", "current_ground", float(row["rated_current_ka"]), "rated_current_ka")
    put("element", "length", float(row["length_km"]), "length_km")
    put("element", "parallel", int(row["parallel"]), "parallel")
    for key, col in [("r1","r_ohm_per_km"), ("x1","x_ohm_per_km"),
                     ("r0","r0_ohm_per_km"), ("x0","x0_ohm_per_km")]:
        note = "用户确认以交接表原值作固定阻抗，不另作温度修正。PF 字段标签 R′(20°C)，运行温度另行登记。" if key == "r1" else ""
        put("type", key, float(row[col]), col, note)
    for key, col in [("c1", "c_nf_per_km"), ("c0", "c0_nf_per_km")]:
        put("type", key, float(row[col])/1000.0, col, "nF/km ÷ 1000 = μF/km")
    meta("b1_us_per_km", "同一正序电容的原始电纳，按 50 Hz 与 bline 回读交叉核对，避免覆盖 cline。")


def transformer(row, put, meta):
    for key,col in [("rating","sn_mva"),("hv_voltage","vn_hv_kv"),("lv_voltage","vn_lv_kv"),
                    ("impedance","uk_percent"),("copper_loss","pcu_kw"),("iron_loss","pfe_kw"),
                    ("no_load_current","i0_percent"),("zero_impedance","uk0_percent")]:
        put("type", key, float(row[col]), col)
    meta("ukr_percent,x_over_r","同一正序阻抗的等价参数，以 uk 与 Pcu 录入；回读 uktrr 和 xtor 交叉核对。")
    meta("zero_sequence_placeholder","交接表零序占位标志，在 type.uk0tr 原样录入对应 uk0_percent。")
    hours = float(row["phase_shift_degree"])/30.0
    name = row["hv_connection"] + row["lv_connection"].lower() + str(int(hours))
    if not hours.is_integer() or name != row["vector_group"]:
        raise ValueError(f"{row['tr_id']} 接线、相移与组别不一致")
    for key,col in [("hv_winding","hv_connection"),("lv_winding","lv_connection")]:
        put("type", key, row[col], col+",vector_group")
    put("type", "clock", hours, "phase_shift_degree,vector_group", "度 ÷ 30 = 接线组钟点数")
    present = int(row["oltc"])
    put("type","tap_installed",present,"oltc")
    put("type","on_load_tap",present,"oltc")
    cols = ("tap_side,tap_neutral,tap_min,tap_max,tap_step_percent,oltc_controlled_bus,"
            "oltc_target_vm_pu,oltc_deadband_pu,oltc_parallel,oltc_blocked_when")
    if not present:
        meta(cols, "交接表为 NA，此变压器无有载调压装置。")
        return
    if row["oltc_controlled_bus"]!=row["lv_bus"] or row["tap_side"]!="hv":
        raise ValueError("未核验的分接或控制侧")
    put("type","tap_side",0,"tap_side","HV 侧")
    for key in ["tap_min","tap_max","tap_neutral"]:
        put("type", key, int(row[key]), key)
    put("type","tap_step",float(row["tap_step_percent"]),"tap_step_percent")
    put("element","tap_position",int(row["tap_neutral"]),"tap_neutral","从中性档位建网，运行方式另设")
    put("element","tap_automatic",1,"oltc")
    put("element","continuous_tap",0,"oltc,tap_min,tap_max","离散分接位置")
    put("element","control_side",1,"oltc_controlled_bus,lv_bus","受控节点为本台已连接的低压母线；t2ldc 为 LV。")
    put("element","control_mode","V","oltc_target_vm_pu","V 模式，直接控制低压母线电压")
    put("element","target_mode",0,"oltc_target_vm_pu","local，取本台显式电压目标与上下界")
    target = float(row["oltc_target_vm_pu"])
    band = float(row["oltc_deadband_pu"])
    put("element","voltage_target",target,"oltc_target_vm_pu")
    put("element","lower_target",target-band,"oltc_deadband_pu,oltc_target_vm_pu","设定值减去单侧死区")
    put("element","upper_target",target+band,"oltc_deadband_pu,oltc_target_vm_pu","设定值加上单侧死区")
    meta("oltc_parallel","两主变并列时启用辅助 ElmTapctrl，iDeltaTapMax=0；分列时各自控制本机低压母线。")
    meta("oltc_blocked_when","运行方式条件：10 kV 母线由发电机构网时，包 2 需在目标场景闭锁调档。")


def plan(kind,row,put,meta):
    if kind=="line":
        line(row,put,meta)
    elif kind=="transformer":
        transformer(row,put,meta)


def controller(put,meta,transformers):
    members = [r for r in transformers if r["oltc"]=="1" and r["oltc_parallel"]=="synchronous"]
    if len(members)!=2:
        raise ValueError("T4 同步调档的两台主变应唯一")
    target = float(members[0]["oltc_target_vm_pu"])
    band = float(members[0]["oltc_deadband_pu"])
    if any(float(r["oltc_target_vm_pu"])!=target or float(r["oltc_deadband_pu"])!=band for r in members):
        raise ValueError("并列组电压设定值或死区不一致")
    put("element","transformers",["@" + r["tr_id"] for r in members],"oltc_parallel,tr_id","交接表中要求并列同步调档的主变")
    put("element","tap_deviation",0,"oltc_parallel","同步档位，最大允许档差 0；TechRef_TapController §2.3.1")
    put("element","target_mode",0,"oltc_target_vm_pu,oltc_deadband_pu","local，显式给出控制母线及电压带")
    put("element","controlled_node","@" + members[0]["oltc_controlled_bus"],"oltc_controlled_bus,oltc_parallel","仅在低压母联合位、两低压母线等电位时启用；取交接表第一台的受控节点")
    put("element","lower_target",target-band,"oltc_deadband_pu,oltc_target_vm_pu")
    put("element","upper_target",target+band,"oltc_deadband_pu,oltc_target_vm_pu")
    put("element","auto_tap",0,"oltc_parallel,oltc_blocked_when","新建基础网络未选择运行方式；同步控制器待并列且无闭锁的场景启用。")
    meta("oltc_parallel,oltc_blocked_when","场景联锁：分列各自调档；并列无闭锁时启用组控；10 kV 由发电机构网时闭锁。正式控制响应待包 2，包 0 锁定全部档位。")

