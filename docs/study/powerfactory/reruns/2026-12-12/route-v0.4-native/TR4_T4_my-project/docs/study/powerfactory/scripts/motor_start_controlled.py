"""Apply controlled pre-start state and collect native ComMot static observables."""
from motor_start_interface import FIELD
import math
from pathlib import Path
from pf_common import Stop
from motor_start_native import (capture, check, configure_static, mot_command, native_channels,
                         prepare_impedance, record, save, set_checked)


class Adjustments:
    def __init__(self):
        self.original={}

    def set(self,obj,field,value):
        key=(obj.GetFullName(),field)
        if key not in self.original:
            self.original[key]=(obj,obj.GetAttribute(field))
        return set_checked(obj,field,value)

    def restore(self):
        for (_,field),(obj,old) in reversed(self.original.items()):
            if obj.GetAttribute(field)!=old:
                set_checked(obj,field,old)
        for (_,field),(obj,old) in self.original.items():
            check(obj.GetAttribute(field)==old,"不能恢复起动冻结输入",obj.GetFullName(),field)


def freeze(engine,snapshot,changes):
    for oid,row in engine.rows["transformer"].items():
        if row["oltc"]=="1" and snapshot["taps"][oid] is not None:
            tr=engine.o[oid]
            changes.set(tr,FIELD["transformer_auto"],0)
            changes.set(tr,FIELD["initial_tap"],snapshot["taps"][oid])
    changes.set(engine.parallel,FIELD["out_of_service"],1)
    for oid,n in snapshot["shunts"].items():
        if n is not None:
            obj=engine.o[oid]
            changes.set(obj,FIELD["switchable_shunt"],0)
            changes.set(obj,FIELD["initial_shunt_steps"],n)
    for obj in list(engine.secondary.values()) + list(engine.sharing.values()):
        changes.set(obj,FIELD["out_of_service"],1)
    for oid,(p,q) in snapshot["source"].items():
        source=engine.o[oid]
        kind=next(t for t in ("external_grid","synchronous_machine","static_generator") if oid in engine.rows[t])
        bus=engine.rows[kind][oid]["bus"]
        if kind=="external_grid" or source.GetAttribute(FIELD["reference_machine"])==1:
            changes.set(source,FIELD["voltage_target"],snapshot["bus"][bus])
        else:
            changes.set(source,FIELD["generator_active_setpoint"],p)
            changes.set(source,FIELD["generator_reactive_setpoint"],q)
    for field in (FIELD["automatic_transformer_taps"],FIELD["automatic_shunt_steps"],FIELD["active_balance"]):
        changes.set(engine.ldf,field,0)


def voltage_pu(channel,nominal):
    check(channel is not None,"缺少静态起动电压")
    scale={"p.u.":1.0,"%":100.0,"kV":nominal}
    check(channel["unit"] in scale,"静态起动电压单位未知",channel)
    value=channel["value"]/scale[channel["unit"]]
    valid=value>=0 if channel["field"]==FIELD["reported_start_voltage"] else value>0
    check(math.isfinite(value) and valid,"静态起动电压无效",channel)
    return value


def prove_static(results,nominal):
    before=voltage_pu(results[FIELD["reported_prestart_voltage"]],nominal)
    during=voltage_pu(results[FIELD["reported_start_voltage"]],nominal)
    after=voltage_pu(results[FIELD["reported_poststart_voltage"]],nominal)
    item=results[FIELD["starting_current_ka"]]
    check(item is not None and item["unit"] in ("kA","A"),"起动电流通道或单位无效",item)
    current=item["value"]/(1000 if item["unit"]=="A" else 1)
    check(math.isfinite(current) and current>0,"起动电流无效",item)
    return before,during,after,current


def solve_start(ctx,engine,cmd,mode,state,report):
    oid=state["motor"]
    spec=engine.rows["motor"][oid]
    terminal=spec["bus"]
    nominal=float(spec["vn_kv"])
    motor=engine.o[oid]
    st=dict(state,section_id=state["base_section"])
    check(abs(float(st[oid+"_p_mw"]))<1e-12,"交接的起动前有功应为零",oid)
    changes=Adjustments()
    try:
        engine.prepare(mode,st)
        check(motor.GetAttribute(FIELD["out_of_service"])==0 and engine.o[spec["switch"]].GetAttribute(FIELD["switch_closed"])==1,
              "目标电动机的开关或母线不具备起动条件",oid)
        changes.set(motor,FIELD["out_of_service"],1)
        ok=engine.solve()
        report["prestart_solve"]=dict(engine.last)
        check(ok,"起动前受控潮流失败",state["state_id"],mode["mode_id"],engine.last)
        base=engine.snapshot()
        report.update(prestart=base,controlled_motor_bus=base["bus"][terminal],phase="起动前受控潮流收敛")
        freeze(engine,base,changes)
        res=capture(ctx.app,engine.ldf)
        report["frozen_prestart_solve"]=res
        check(res["rc"]==0 and res["load_flow_valid"],"冻结后的起动前潮流失败",res)
        frozen=engine.snapshot()
        report["frozen_prestart"]=frozen
        check(frozen["taps"]==base["taps"] and frozen["shunts"]==base["shunts"],"分接位置或电容档位冻结失败")
        typ=motor.GetAttribute(FIELD["equipment_type"])
        changes.set(typ,FIELD["complete_rx"],typ.GetAttribute(FIELD["complete_rx"]))
        _,report["impedance"]=prepare_impedance(motor,spec)
        changes.set(motor,FIELD["out_of_service"],0)
        post_p=float(state["motor_p_after_mw"])
        changes.set(motor,FIELD["generator_active_setpoint"],post_p)
        changes.set(motor,FIELD["generator_reactive_setpoint"],post_p*math.tan(math.acos(float(spec["cos_phi"]))))
        report["command"]=configure_static(ctx,cmd,motor)
        report["execution"]=capture(ctx.app,cmd)
        check(report["execution"]["rc"]==0,"原生静态起动命令失败",state["state_id"],mode["mode_id"],report["execution"]["messages"])
        result=report["execution"]
        msgs="\n".join(result["messages"]).lower()
        check(result["short_circuit_valid"] and ("静态仿真" in msgs or "static simulation" in msgs),
              "未证实本次原生静态接通阶段",result["messages"])
        errors=[s for s in result["messages"] if s.lower().startswith(("错误","error","fatal"))
                or "未收敛" in s or "did not converge" in s.lower()]
        check(not errors,"静态起动子计算含原生错误",errors)
        results=native_channels(motor)
        report["results"]=results
        before,motor_report_during,after,current=prove_static(results,nominal)
        term_result=record(engine.o[terminal],FIELD["terminal_positive_sequence_voltage"])
        check(term_result and term_result["unit"]=="p.u." and term_result["value"] is not None
              and math.isfinite(term_result["value"]) and term_result["value"]>=0,"接通瞬间母线正序电压不可用",terminal,term_result)
        during=term_result["value"]
        report["raw_motor_report_during_pu"]=motor_report_during
        report["during_bus"]=dict(object=engine.o[terminal].GetFullName(),**term_result)
        report["prestart_delta_pu"]=before-frozen["bus"][terminal]
        report["declared_current_kA_at_nominal"]=float(spec["lrc_pu"])*float(spec["s_rated_mva"])/(math.sqrt(3)*nominal)
        report["current_minus_locked_rotor_kA"]=current-report["declared_current_kA_at_nominal"]*during
        report["during_observations"]={s:{f:record(engine.o[s],f) for f in (FIELD["measured_voltage"],FIELD["terminal_positive_sequence_voltage"],FIELD["terminal_positive_sequence_voltage_kv"])}
                                         for s in ("BUS_LOAD_10_I","BUS_LOAD_10_II")}
        report["source_observations"]={s:{f:record(engine.o[s],f) for f in (FIELD["terminal_initial_sc_current"],FIELD["terminal_positive_sequence_current"],FIELD["terminal_current"])}
                                         for s in engine.ids["static_generator"] if s in base["source"]}
        post={"taps":{k:engine.o[k].GetAttribute(FIELD["initial_tap"]) for k,r in engine.rows["transformer"].items() if r["oltc"]=="1"},
              "shunts":{k:engine.o[k].GetAttribute(FIELD["initial_shunt_steps"]) for k in base["shunts"]}}
        report["post_command_controls"]=post
        for typ in ("taps","shunts"):
            for k,v in post[typ].items():
                check(base[typ][k] is None or base[typ][k]==v,"起动期间控制状态变化",k,v)
        report.update(poststart_voltage_pu=after,phase="静态起动已取数")
        return dict(state_id=state["state_id"],mode_id=mode["mode_id"],motor_id=oid,bus_id=terminal,
                    vm_before_pu=before,vm_during_pu=during,i_start_ka=current)
    finally:
        try:
            changes.restore()
            report["restored_adjustments"]=len(changes.original)
        finally:
            engine.close()
            report["scenario_restored"]=ctx.app.GetActiveScenario() is None
            check(report["scenario_restored"],"场景未退出")


def body(ctx):
    from controlled_state import ControlledState
    app=ctx.app
    check(app.GetActiveScenario() is None,"包7需在基础算例启动")
    engine=ControlledState(ctx)
    cmd=mot_command(ctx)
    modes=ctx.read("modes.csv")
    states=ctx.read("motor_start_states.csv")
    available={"BOTH":{"MINE","NEW","ISLAND"},"MINE_ONLY":{"MINE","ISLAND"},
               "NEW_ONLY":{"NEW","ISLAND"},"NONE":{"ISLAND"}}
    def permitted(mode,state):
        return [a for a in state["availability_matched"].split(";") if mode["pcc"] in available[a]]
    plans=[(m,s) for m in modes for s in states if permitted(m,s)]
    plan_ids=[(m["mode_id"],s["state_id"]) for m,s in plans]
    check(len(plan_ids)==len(set(plan_ids)) and len(plan_ids)>0,"起动工况重复或为空")
    journal=dict(method="ComMot static, Complete at starting",workspace=app.GetWorkspaceDirectory(),
                 project=app.GetActiveProject().GetFullName(),study_case=app.GetActiveStudyCase().GetFullName(),
                 study_time=app.GetStudyTimeObject().GetAttribute(FIELD["study_time"]),grid=engine.grid.GetFullName(),
                 cmd=cmd.GetFullName(),planned=plan_ids,cases=[])
    path=Path(ctx.exports)/"pkg7_run.json"
    rows=[]
    try:
        for mode,state in plans:
            item=dict(state=state["state_id"],mode=mode["mode_id"],motor=engine.o[state["motor"]].GetFullName(),availability=permitted(mode,state))
            journal["cases"].append(item)
            try:
                rows.append(solve_start(ctx,engine,cmd,mode,state,item))
            except Exception as exc:
                item["error"]=str(exc)
                if isinstance(exc,Stop):
                    item["details"]=exc.items
                raise
            finally:
                save(path,journal)
        stream,writer=ctx.writer("pkg7_motor.csv")
        with stream:
            writer.writerows(rows)
        journal["completed"]=len(rows)
    finally:
        engine.close()
        save(path,journal)
