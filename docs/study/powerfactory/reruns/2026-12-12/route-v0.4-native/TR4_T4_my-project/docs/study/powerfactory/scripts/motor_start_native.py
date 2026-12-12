"""TR4 T4 native static motor starting, PF 2024 24.0.2."""
from motor_start_interface import FIELD

import json
import math
from pathlib import Path
from pf_common import Stop


def check(ok, why, *values):
    if not ok:
        raise Stop(why, [str(v) for v in values])


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8")


def record(obj, field):
    if not obj.HasAttribute(field):
        return None
    value=obj.GetAttribute(field)
    if hasattr(value,"GetFullName"):
        value=value.GetFullName()
    if isinstance(value,float) and not math.isfinite(value):
        return dict(field=field,description=obj.GetAttributeDescription(field),
                    unit=obj.GetAttributeUnit(field).strip(),value=None,raw_status=str(value))
    return dict(field=field,description=obj.GetAttributeDescription(field),
                unit=obj.GetAttributeUnit(field).strip(),value=value)


def set_checked(obj, field, value):
    check(obj.HasAttribute(field), "缺少必需的原生字段", obj.GetFullName(), field)
    code=obj.SetAttribute(field,value)
    got=obj.GetAttribute(field)
    equal=(got==value or (isinstance(value,(float,int)) and
                         isinstance(got,(float,int)) and math.isclose(got,value,rel_tol=1e-7,abs_tol=1e-10)))
    check(code in (None,0) and equal, "写入回读不符", obj.GetFullName(), field, value, got, code)
    return got


def active_grid(ctx):
    gs=[s for s in ctx.app.GetProjectFolder(ctx.iface.v("build.folders.network")).GetContents(FIELD["network_filter"],1)
        if s.loc_name==ctx.iface.v("project.name")]
    check(len(gs)==1 and gs[0] in ctx.app.GetCalcRelevantObjects(FIELD["network_filter"]),"活动电网身份不符",gs)
    return gs[0]


def mot_command(ctx):
    case=ctx.app.GetActiveStudyCase()
    cls=ctx.iface.v("commands.motor_starting")
    cmds=case.GetContents("*."+cls,0)
    check(len(cmds)<=1,"有多个电动机起动命令",cmds)
    cmd=cmds[0] if cmds else case.CreateObject(cls,"T4_Static_Motor_Starting")
    check(cmd is not None,"不能创建电动机起动命令")
    return cmd


def capture(app, command):
    win=app.GetOutputWindow()
    before=list(win.GetContent() or [])
    rc=command.Execute()
    after=list(win.GetContent() or [])
    messages=after[len(before):] if after[:len(before)]==before else after
    return dict(rc=rc,load_flow_valid=bool(app.IsLdfValid()),short_circuit_valid=bool(app.IsShcValid()),messages=messages)


def native_channels(motor):
    fields=(FIELD["reported_prestart_voltage"],FIELD["reported_start_voltage"],FIELD["reported_poststart_voltage"],FIELD["starting_current_ka"],FIELD["starting_current_pu"],FIELD["starting_pf_observed"],FIELD["native_success"],FIELD["approximate_start_time"])
    return {f:record(motor,f) for f in fields}


def configure_static(ctx,cmd,motor):
    input_field=ctx.opt("motor_starting.motor_attr")
    set_checked(cmd,input_field,motor)
    set_checked(cmd,FIELD["simulation_type"],1)
    set_checked(cmd,FIELD["display_stage"],1)
    conf={k:record(cmd,k) for k in (input_field,FIELD["simulation_type"],FIELD["display_stage"],FIELD["static_results"],FIELD["dynamic_results"])}
    direct=motor.GetAttribute(FIELD["first_cubicle"]).GetAttribute(FIELD["terminal_at_cubicle"])
    terminal=cmd.GetMotorTerminal(motor)
    switch=cmd.GetMotorSwitch(motor)
    conf["terminal"]=terminal.GetFullName() if terminal is not None else None
    conf["switch"]=switch.GetFullName() if switch is not None else None
    conf["cubicle_terminal"]=direct.GetFullName()
    if terminal is not None:
        check(terminal==direct,"原生起动命令所选母线与电机间隔不符",conf)
    return conf


def prepare_impedance(motor,info):
    typ=motor.GetAttribute(FIELD["equipment_type"])
    check(typ is not None and typ.GetClassName()==FIELD["asynchronous_type"], "目标电动机类型不符", motor.GetFullName())
    lrc=float(info["lrc_pu"])
    pfc=float(info["start_cos_phi"])
    pre={k:record(typ,k) for k in (FIELD["complete_rx"],FIELD["locked_rotor_multiplier"],FIELD["start_pf_nameplate"],FIELD["transient_model"],FIELD["motor_voltage"],FIELD["mechanical_rating"],FIELD["efficiency"],FIELD["rated_pf"])}
    check(pre[FIELD["transient_model"]]["value"]==0 and math.isclose(pre[FIELD["locked_rotor_multiplier"]]["value"],lrc)
          and math.isclose(pre[FIELD["start_pf_nameplate"]]["value"],pfc,rel_tol=1e-6),"堵转参数与交接不符",pre)
    new_rx=pfc/math.sqrt(1-pfc*pfc)
    actual=set_checked(typ,FIELD["complete_rx"],new_rx)
    return typ,dict(type=typ.GetFullName(),before=pre,starting_rx=actual)
