"""Read native PV curves and qualify the maximum demand independently of solver return code."""
from pv_measurement import scan_result, classified_messages
from pf_common import Stop


def take_curve(ctx, key, pv, station, base, demand, curve_writer, peak_writer, evidence):
    def checked_write(field,value):
        if not pv.HasAttribute(field):
            raise Stop("PV 功能字段在本机不存在",[field])
        pv.SetAttribute(field,value)
        if pv.GetAttribute(field)!=value:
            raise Stop("PV 命令输入回读不同",[field])
    cfg=ctx.iface.v("options.pv_scan")
    for entry in ("include_motors","base_only","initial_at_operating_point","record_all_buses","iteration_limit"):
        field,value=cfg[entry]["value"]
        checked_write(field,value)
    checked_write(ctx.opt("pv_curves.scale_attr"),ctx.opt("pv_curves.scale_all_loads"))
    window=ctx.app.GetOutputWindow()
    before=list(window.GetContent() or [])
    rc=pv.Execute()
    after=list(window.GetContent() or [])
    messages=after[len(before):] if after[:len(before)]==before else after
    result_record={"key":key,"rc":rc,"native_messages":messages,"native_warnings":classified_messages(messages)}
    evidence.append(result_record)
    nose=None
    if rc==0:
        result=ctx.get(pv,"command.result_object")
        if result is None:
            raise Stop("PV 命令缺少原生结果文件",[str(key)])
        curve,nose,extra=scan_result(result,station,ctx.attr("bus.vm_pu"),demand,base,messages,ctx.opt("pv_curves.scale_variable"))
        result_record.update(extra)
        for row in curve:
            curve_writer.writerow({**key,**row})
    result_record["nose_observed"]=bool(nose)
    peak_writer.writerow({**key,**(nose or {"load_scale_max":"NA","critical_bus":"NA"})})
