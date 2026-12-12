"""Audit and tabulate the retained native F2 resistance sweep."""
from collections import Counter
import csv
import gzip
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAP = 604.8431391510366
ON = .5
CASES = {
    "LL_main":"两相，LF2 主保护",
    "LL_backup":"两相，BC10 后备",
    "LLG_main":"两相接地，LF2 主保护",
    "LLG_backup":"两相接地，BC10 后备",
}
ROOTS = {"base":HERE/"base", "refined":HERE/"refined",
         "fine":HERE/"refined/fine", "extended":HERE/"refined/extended",
         "tolerance":HERE/"refined/tolerance"}


def ms(value):
    return None if value is None else 1000*value


def rows():
    results=[]
    for batch, folder in ROOTS.items():
        for file in sorted(folder.glob("*ohm.json")):
            record=json.loads(file.read_text(encoding="utf-8"))
            if not record.get("trace"):
                results.append(dict(batch=batch,case=record["case"],resistance_ohm=record["Rf_ohm"],
                                    status=record["category"],record=str(file.relative_to(HERE))))
                continue
            assert record["fault_readback"]["R_f_unit"]=="Ohm"
            assert abs(record["fault_readback"]["R_f"]-record["Rf_ohm"])<1e-7
            assert record["fault_readback"]["X_f"]==0
            assert record["fault_readback"]["code"]==(3 if record["case"].startswith("LLG") else 1)
            assert not any(event["kind"]=="EvtSwitch" for event in record["input_events"])
            stop=record.get("stop_s",2.4)
            opened=record["opens_s"]
            tripped=record["trips_s"]
            expected=record["expected"]
            first_open=ON+min(opened.values(), default=stop-ON)
            trace=folder/record["trace"]
            with gzip.open(trace, mode="rt", encoding="utf-8",newline="") as source:
                readings=[{k:float(v) for k,v in r.items()} for r in csv.DictReader(source)]
            active=[r for r in readings if ON-1e-9<=r["time_s"]<=first_open+1e-8]
            actual_max=max(1000*abs(r["ES2_I"+p]) for r in active for p in "ABC")
            assert abs(record["ESS2_faulted_peak_A"]-actual_max)<1e-7
            found_open={key[:-7] for key in readings[0] if key.endswith("_closed")
                        and any(r[key]<.5 for r in readings if r["time_s"]>=ON)}
            assert found_open==opened.keys()
            diagnostic=record["relays"][expected]
            row=dict(batch=batch,case=record["case"],resistance_ohm=record["Rf_ohm"],
                    expected=expected,status=record["category"],step_ms=ms(record["dt_s"]),
                    simulation_end_s=record["last_s"],trip_ms=ms(tripped.get(expected)),
                    open_ms=ms(opened.get(expected)),breakers_opened="+".join(opened),
                    ESS2_faulted_peak_A=actual_max, cap_limit_A=CAP, cap_ok=actual_max<=CAP+1e-6,
                    pickup_setting_A=record["settings"][expected]["pickup_A"],
                    minimum_line_voltage_setting_pu=record["settings"][expected]["minimum_line_voltage_pu"],
                    primary_CT_peak_after_35ms_A=diagnostic["ct_sample_peak_after_35ms_A"],
                    secondary_LL_min_after_35ms_V=diagnostic["secondary_min_V_after_35ms"],
                    first_native_pickup_ms=ms(diagnostic["first_oc_s"]),
                    first_permit_ms=ms(diagnostic["first_permission_s"]),
                    longest_native_pickup_ms=ms(diagnostic["native_pickup_longest_s"]),
                    longest_voltage_permit_ms=ms(diagnostic["permission_longest_s"]),
                    longest_pickup_and_permit_ms=ms(diagnostic.get("native_pickup_and_permission_longest_s")),
                    branch_after_open_plus25ms_A=record["branch_after_open_plus25ms_A"],
                    L1_final_pu=record["L1_final_pu"],L2_final_pu=record["L2_final_pu"],
                    F2_final_pu=record["F2_final_pu"],motor1_final_pu=record["motor1_final_pu"],
                    PCS_trip=not record["checks"]["no_PCS_trip"],
                    numerical_warning_count=sum(record["numerical_warnings"].values()),
                    record=str(file.relative_to(HERE)),waveform=str(trace.relative_to(HERE)))
            results.append(row)
    return sorted(results,key=lambda r:(r["case"],r["resistance_ohm"],list(ROOTS).index(r["batch"])))


def analysis(results):
    summary={}
    for batch in ROOTS:
        items=[r for r in results if r["batch"]==batch]
        if items:
            summary[batch]=dict(categories=dict(Counter(r["status"] for r in items)),
                                max_current_A=max((r["ESS2_faulted_peak_A"] for r in items if "ESS2_faulted_peak_A" in r),default=None),
                                cases={})
        for case in CASES:
            local=[r for r in items if r["case"]==case]
            if not local:
                continue
            passed=[r["resistance_ohm"] for r in local if r["status"]=="pass"]
            fail=[r["resistance_ohm"] for r in local if r["status"]=="no_clear"]
            transitions=[]
            for a,b in zip(local,local[1:]):
                if a["status"]!=b["status"]:
                    transitions.append([a["resistance_ohm"],a["status"],b["resistance_ohm"],b["status"]])
            summary[batch]["cases"][case]=dict(highest_sample_pass_ohm=max(passed,default=None),
                 lowest_sample_no_clear_ohm=min(fail,default=None),transitions=transitions)
    return summary


def plot(results):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.font_manager import FontProperties
    from matplotlib.lines import Line2D
    font=FontProperties(fname="C:/Windows/Fonts/msyh.ttc")
    fig,axes=plt.subplots(2,2,figsize=(12,8))
    for ax,(case,title) in zip(axes.flat,CASES.items()):
        subset=[r for r in results if r["case"]==case and "open_ms" in r]
        last_open=max((r["open_ms"] for r in subset if r["status"]=="pass"),default=740)
        failure_strip=max(800,50*((int(last_open)+89)//50))
        for batch,marker,color in (("base","o","#12699F"),("refined","o","#12699F"),
                                    ("fine","s","#6D4EAF"),("tolerance","^","#087F73"),
                                    ("extended","D","#9A552A")):
            group=[r for r in subset if r["batch"]==batch]
            for r in group:
                if r["status"]=="pass":
                    ax.scatter(r["resistance_ohm"],r["open_ms"],marker=marker,color=color,s=34,
                               facecolors="none" if batch in ("fine","tolerance") else color,zorder=4)
                else:
                    ax.scatter(r["resistance_ohm"],failure_strip,marker=marker,color="#C74140",s=34,
                               facecolors="none" if batch in ("fine","tolerance") else "#C74140",zorder=4)
        ax.set_title(title,fontproperties=font,fontsize=12,loc="left")
        ax.axhline(failure_strip, color="#E2C9CB", linewidth=.8,linestyle="dotted")
        if failure_strip > 2000:
            ax.axhline(2000,color="#667480",linewidth=.85,linestyle="--")
        ax.text(.2,failure_strip+7,"未达到闭环判据",color="#A13B40",fontproperties=font,fontsize=8)
        ax.set_ylim(440 if "main" in case else 647,failure_strip+30)
        ax.set_xlim(-.4,33)
        ax.set_xlabel("故障电阻 Rf (Ω)",fontproperties=font)
        ax.set_ylabel("故障投入至分位 (ms)",fontproperties=font)
        ax.grid(axis="y",alpha=.18)
    fig.suptitle("7 号单 ES2｜F2 过渡电阻与主后备切除",fontproperties=font,fontsize=18,ha="left",x=.075)
    fig.legend(handles=[Line2D([0],[0],linestyle="none",marker="o",color="#12699F",label="名义 0.50 ms"),
                       Line2D([0],[0],linestyle="none",marker="s",markerfacecolor="none",color="#6D4EAF",label="减半至 0.25 ms"),
                       Line2D([0],[0],linestyle="none",marker="^",markerfacecolor="none",color="#087F73",label="欠压门偏差"),
                       Line2D([0],[0],linestyle="none",marker="D",color="#9A552A",label="延长观察"),
                       Line2D([0],[0],linestyle="none",marker="o",color="#C74140",label="未达到闭环判据")],
               loc="lower center",ncols=5,prop=font,frameon=False)
    fig.tight_layout(rect=(0,.04,1,.95))
    fig.savefig(HERE/"F2电阻与保护分位.png",dpi=165)
    plt.close(fig)


def main():
    data=rows()
    assert data
    fields=list(dict.fromkeys(k for r in data for k in r))
    with (HERE/"resistance_sweep.csv").open("w",encoding="utf-8-sig",newline="") as sink:
        writer=csv.DictWriter(sink,fieldnames=fields)
        writer.writeheader()
        writer.writerows(data)
    summary=analysis(data)
    (HERE/"sweep_summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    plot(data)
    print(json.dumps(summary,ensure_ascii=False))


if __name__=="__main__":
    main()

