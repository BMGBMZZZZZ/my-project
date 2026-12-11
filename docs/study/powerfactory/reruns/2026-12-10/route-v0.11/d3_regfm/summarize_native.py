"""从 PowerFactory 原生单机 RMS 通道计算稳态和切除后验收指标。"""
from collections import defaultdict
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from study_io import read_csv, write_json


def span(rows,key):
    values=[r[key] for r in rows]
    return max(values)-min(values)


def summarize(traces):
    events=defaultdict(list)
    for raw in (row for trace in traces for row in read_csv(trace)):
        events[raw["mode"],raw["scenario"]].append({k:float(v) for k,v in raw.items()
                                                   if k not in {"mode","scenario"}})
    result=[]
    for (mode,event),rows in events.items():
        last=rows[-1]["time_s"]
        row=dict(mode=mode,scenario=event,stop_s=last,records=len(rows),
                 maximum_trip_signal=max(r["trip"] for r in rows))
        if event=="no_event":
            row.update(voltage_span=span(rows,"voltage_pu"),frequency_span_hz=span(rows,"frequency_hz"),
                       current_span_ka=span(rows,"current_ka"),active_span_mw=span(rows,"active_mw"))
            row["flat_pass"]=last>=9.999 and row["voltage_span"]<=1e-4 and row["frequency_span_hz"]<=1e-3
        elif event=="load_step":
            previous=[r for r in rows if r["time_s"]<0.5][-1]
            initial=next(r for r in rows if r["time_s"]>0.5001)
            increase=(initial["active_mw"]-previous["active_mw"])/100.8
            dt=initial["time_s"]-0.5
            measured=(initial["frequency_hz"]-previous["frequency_hz"])/dt
            reference=-50*increase/4
            deviation=abs(measured/reference-1)*100 if abs(reference)>1e-8 else None
            row.update(initial_rocof_hz_per_s=measured,reference_rocof_hz_per_s=reference,
                       step_p_pu=increase,rocof_deviation_pct=deviation,rocof_pass=deviation is not None and deviation<=5,
                       final_frequency_hz=rows[-1]["frequency_hz"],droop_predicted_hz=50*(1-0.04*increase))
        elif event=="sustained_limit":
            during=[r for r in rows if 0.55<=r["time_s"]<=3.05]
            max_normal=100.8/(3**0.5*35)
            limited_duration=during[-1]["time_s"]-during[0]["time_s"] if during else 0.
            row.update(min_during_voltage_pu=min((r["voltage_pu"] for r in during),default=None),
                       min_during_current_ka=min((r["current_ka"] for r in during),default=None),
                       duration_checked_s=limited_duration)
            row["no_trip_while_limiting"]=bool(during) and limited_duration>2 and row["maximum_trip_signal"]<0.5 and (
                row["min_during_voltage_pu"]>0.3 and row["min_during_current_ka"]>max_normal)
        else:
            # Ignore the two switching instants and the first and last 50 ms of the fault.
            target=1.829 if event.endswith("_k11") else 2.494
            on=[r["current_ka"] for r in rows if 0.55<=r["time_s"]<=1.95]
            after=[r for r in rows if r["time_s"]>=2.]
            p0=rows[0]["active_mw"]
            freq=[abs(r["frequency_hz"]-50)<=0.5 for r in after]
            valid=[f and abs(r["active_mw"]-p0)<=0.02*100.8 for r,f in zip(after,freq)]
            pos=max((i for i,v in enumerate(valid) if not v),default=-1)+1
            recovery=after[pos]["time_s"]-2 if pos<len(after) and last-after[pos]["time_s"]>=0.5 else None
            row.update(max_ka=max(on,default=None),min_ka=min(on,default=None),target_ka=target,
                       level_pass=bool(on) and max(abs(i/target-1) for i in on)<=0.02,
                       recovered_after_s=recovery,volt_at_fault_pu=min(r["voltage_pu"] for r in rows))
        result.append(row)
    return result,events


def draw(events):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig,axes=plt.subplots(2,2,figsize=(11,6),layout="constrained")
    traces=(("voltage_pu","PCC voltage (p.u.)"),("current_ka","Converter RMS current (kA)"),
            ("frequency_hz","Controller frequency (Hz)"),("active_mw","Converter active power (MW)"))
    for ax,(key,label) in zip(axes.flat,traces):
        for mode,color in (("A1","#146488"),("B1","#a4542d")):
            rows=events.get((mode,"cleared_fault"),[])
            if rows:
                ax.plot([r["time_s"] for r in rows],[r[key] for r in rows],label=mode,color=color)
        ax.set(xlabel="Time (s)",ylabel=label)
        ax.grid(alpha=0.2)
        if ax.lines:
            ax.legend(frameon=False)
    fig.savefig(HERE/"native_curves.png",dpi=160)
    plt.close(fig)


if __name__=="__main__":
    available=[p for p in (HERE/"native_bench_traces.csv",HERE/"native_bench_traces_sensitivity.csv",
                            HERE/"native_bench_traces_load_limit.csv",
                            HERE/"native_bench_traces_load_step.csv") if p.is_file()]
    metrics,events=summarize(available)
    write_json(HERE/"native_metrics.json",metrics)
    draw(events)
    print(metrics)
