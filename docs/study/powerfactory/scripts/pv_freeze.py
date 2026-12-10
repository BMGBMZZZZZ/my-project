"""Freeze PowerFactory's native base-point tap, shunt and source outputs for a PV curve.
初版未在 PowerFactory 中运行过。正式测试数据由对应运行记录给出。
"""
from contextlib import contextmanager
from math import isfinite
from pkg0_model_check import Case
from pf_common import Stop


@contextmanager
def frozen_operating_point(ctx, ids, ldf, section, reference, base_voltage, native_controllers):
    """The project voltage stability study uses one ideal slack per electrical island."""
    record=Case(ctx,ldf,section["section_id"])
    modes=ctx.iface.v("options.pv_scan")
    native={category:modes[category]["value"] for category in
            ("solved_tap","solved_shunt","disable_secondary","disable_q_limits","disable_tap","disable_shunt")}
    controls={}
    injections={}
    try:
        # Snapshot native values together while the controlled base load flow is valid.
        for group, solved, input_key in (("transformer","solved_tap","transformer.tap_pos"),
                                          ("shunt","solved_shunt","shunt.steps")):
            for oid in ids[group]:
                obj=ctx.obj(oid)
                if obj.IsEnergized():
                    attr=native[solved]
                    if not obj.HasAttribute(attr):
                        raise Stop("缺少原生调节位置",[oid,attr])
                    value=obj.GetAttribute(attr)
                    if not isfinite(value) or int(value)!=value:
                        raise Stop("调节位置不是整数",[oid,str(value)])
                    controls[oid]=(input_key,int(value))
        for group in ("static_generator","synchronous_machine"):
            for oid in ids[group]:
                obj=ctx.obj(oid)
                if oid!=reference and obj.IsEnergized() and not ctx.get(obj,"common.out_of_service"):
                    injections[oid]=(ctx.get(obj,"source.p_mw"),ctx.get(obj,"source.q_mvar"))
        slack_voltage = None
        if reference in ids["static_generator"] + ids["synchronous_machine"]:
            term = ctx.obj(reference).GetNode(0)
            slack_voltage = ctx.get(term,"bus.vm_pu")
        for controller in native_controllers:
            record.write(controller,ctx.attr("common.out_of_service"),1)
        if slack_voltage is not None:
            record.set(reference,"source.control_mode",ctx.attr("source.control_mode_v"))
            record.set(reference,"source.v_setpoint_pu",slack_voltage)
        for oid,(key,value) in controls.items():
            record.set(oid,key,value)
        for oid,(p,q) in injections.items():
            record.set(oid,"source.reference_machine",0)
            record.set(oid,"source.control_mode",ctx.attr("source.control_mode_pq"))
            record.set(oid,"source.p_set_mw",p)
            record.set(oid,"source.q_set_mvar",q)
        for key in ("disable_secondary","disable_q_limits","disable_tap","disable_shunt"):
            field,value=native[key]
            record.write(ldf,field,value)
        rc=ldf.Execute()
        valid=bool(ctx.app.IsLdfValid())
        if rc or not valid:
            raise Stop("冻结控制的基态潮流无有效结果",[section["section_id"],str(rc),str(valid)])
        voltage={oid:ctx.get(ctx.obj(oid),"bus.vm_pu") for oid in base_voltage}
        largest=max(abs(voltage[oid]-base_voltage[oid]) for oid in voltage)
        if largest>0.0005:
            raise Stop("冻结控制前后基态电压无法复现",[section["section_id"],str(largest)])
        demand=0
        for oid in ids["load"]+ids["motor"]:
            obj=ctx.obj(oid)
            if obj.IsEnergized():
                group="load" if oid in ids["load"] else "motor"
                demand+=max(0.0,ctx.get(obj,group+".p_meas_mw"))
        if demand<=0:
            raise Stop("基态可缩放负荷不存在",[section["section_id"]])
        yield voltage,demand,{"native_controls":controls,"fixed_injections":injections,
                              "max_change_base_voltage_pu":largest,"fixed_base_rc":rc,"fixed_base_valid":valid}
    finally:
        record.restore()
