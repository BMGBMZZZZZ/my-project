"""Audit native actions, join T3 budget rows, and plot static time-current evidence."""
import csv
import json
import os
from pathlib import Path
import sys
from collections import Counter
from tempfile import TemporaryDirectory
HERE=Path(__file__).resolve().parent
sys.stdout.reconfigure(encoding="utf-8")

def read(name):
    with (HERE/name).open(encoding="utf-8-sig",newline="") as h:return list(csv.DictReader(h))

def put(name,data):
    with (HERE/name).open("w",encoding="utf-8-sig",newline="") as h:
        fields=list(dict.fromkeys(k for row in data for k in row))
        w=csv.DictWriter(h,fieldnames=fields)
        w.writeheader()
        w.writerows(data)

def compact_summary(t1,t4,trace):
    buckets={}
    def bucket(name,count,test):
        rows=[r for r in t4 if test(r)]
        buckets[name]=dict(checked=len(rows),expected=count,output=sum(bool(r["native_relay_s"]) for r in rows),
          warnings=sum(int(r["warnings"])>0 for r in rows))
        assert len(rows)==count,(name,count,len(rows))
    def approved(r):
        return (r["mode"]=="M21" and r["method"]=="complete" and
                r["bess_count"]=="4" and r["fault"]=="3PH") or r["method"].startswith("iec")
    bucket("feeder_phase",80,lambda r:approved(r) and r["relay"]==r["location"] and r["fault"]!="LG")
    bucket("feeder_earth_iec",16,lambda r:r["method"].startswith("iec") and r["relay"]==r["location"] and r["fault"]=="LG")
    bucket("line_internal_phase",240,lambda r:approved(r) and r["zone"]=="internal" and r["fault"]!="LG" and r["relay"].startswith("87"))
    bucket("line_external_and_feeder",576,lambda r:approved(r) and r["zone"]!="internal" and r["relay"].startswith("87"))
    line_earth = [r for r in t4 if r["method"].startswith("iec") and r["zone"]=="internal" and r["fault"]=="LG" and r["relay"].startswith("87")]
    buckets["line_internal_earth_iec"]=dict(checked=len(line_earth),output=sum(bool(r["native_relay_s"]) for r in line_earth),
        no_output=sum(not r["native_relay_s"] for r in line_earth))
    res={"t1_points":len(t1),"t4_measurements":len(t4),"trace_cases":len(trace)//6,"native_protect_readback":buckets,
         "assessments":dict(Counter(r["assessment"] for r in t4))}
    return res

def numerical_join(t4,t3):
    decisions={(r["source_line"],r["scenario"]):r for r in t3 if r["source_file"]=="t1_pf_faults.csv"}
    records=[]
    for row in t4:
        key=(row["t1_line"],"normal")
        plan=decisions.get(key)
        if not plan or row["expected_class"] not in ("main","diff_external","feeder_earth_alarm"):continue
        measured=row["native_relay_s"]
        if row["expected_class"]=="diff_external":
            wanted=None
            note="区外纵差应制动，比较本级是否有出口。区外母差时限另列。"
        elif row["expected_class"]=="feeder_earth_alarm":
            wanted=None
            note="单相接地按选线或告警，相过流无计划跳闸。"
        else:
            wanted=float(plan["initiating_trip_s"]) if plan["initiating_trip_s"] else None
            note="加计原生模板的测量、启动和方向元件时间。"
        if row["assessment"]=="reference_only_model_limits":
            note="完全法岛内不对称或单机初态受限。保留原生读回，采用 K4 做符合口径的计算判断。"
        elif wanted is not None and not measured:
            note="计算名义时间有预算，原生元件未出口。保留为无出口，不计选择性通过。"
        records.append(dict(t3_point=plan["point_id"],source_line=row["t1_line"],method=row["method"],mode=row["mode"],
            location=row["location"],fault=row["fault"],scenario="normal",relay=row["relay"],primary_a=(1000*float(row["relay_primary_ka"]) if row["relay_primary_ka"] else None),
            t3_expected_command_s=wanted,t3_expected_open_s=wanted+.06 if wanted is not None else None,
            pf_reported_command_s=measured,pf_prospective_open_s=row["native_prospective_switch_s"],
            delta_ms=(float(measured)-wanted)*1000 if wanted is not None and measured else None,
            decision=row["assessment"],explanation=note))
    return records

def chart(t4,trace):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    font=font_manager.FontProperties(fname="C:/Windows/Fonts/msyh.ttc")
    plt.rcParams["axes.unicode_minus"]=False
    fig,plots=plt.subplots(1,2,figsize=(12.8,5.8),layout="constrained")
    fig.set_facecolor("white")
    fig.suptitle("T4 两类间隔 · 电流定值与 PF 原生出口",fontproperties=font,fontsize=18,color="#12354c")
    colors={"LOAD_I_IMPORTANT":"#057778","LOAD_I_GENERAL":"#1e528a","87_new":"#67518e","87_load":"#a16598","67_new":"#b05820","67_load":"#dd8734"}
    for idx,(ax,tags,title) in enumerate(zip(plots,[("LOAD_I_IMPORTANT","LOAD_I_GENERAL"),("87_new","87_load","67_new","67_load")],
                              ("10 kV 代表馈线末端","35 kV 站间Ⅰ回区内"))):
        for tag in tags:
            for zone,marker in (("1","o"),("2","^")):
                data=[r for r in t4 if r["relay"]==tag and r["study_zone"]==zone and r["native_relay_s"] and not int(r["warnings"]) and
                      float(r["relay_primary_ka"])>0 and r["fault"]!="LG" and
                      ((zone=="1" and r["method"] in ("iec_min","iec_max")) or (zone=="2" and r["fault"]=="3PH" and r["bess_count"]=="4")) and
                      ((idx==0 and r["location"]==tag) or (idx==1 and r["zone"]=="internal"))]
                if not data:continue
                label={"LOAD_I_IMPORTANT":"重要","LOAD_I_GENERAL":"一般","87_new":"87L 新能源端","87_load":"87L 负荷端","67_new":"67 新能源端","67_load":"67 负荷端"}[tag]
                ax.scatter([1000*float(r["relay_primary_ka"]) for r in data],[1000*float(r["native_relay_s"]) for r in data],
                           c=colors[tag],alpha=.48,s=18,marker=marker,label=f"{label}  区{zone}")
                if idx==0 or tag.startswith("67"):
                    pickup=330 if tag.endswith("IMPORTANT") else 770 if idx==0 else 860
                    y=1000*float(data[0]["native_relay_s"])
                    ax.hlines(y,pickup,26000,colors=colors[tag],linestyles=":",lw=.75,alpha=.52)
        ax.set_xscale("log")
        ax.set_xlim(40 if idx else 260,30000)
        ax.set_ylim(0,1020)
        ax.set_title(title,fontproperties=font,fontsize=13,pad=8)
        ax.set_xlabel("本端测量相电流（一次 A）",fontproperties=font)
        ax.grid(True,which="both",alpha=.18)
        ax.legend(loc="upper left" if idx==0 else "center left",prop=font,ncols=2,frameon=False,fontsize=8)
    plots[0].set_ylabel("继电器出口时间（ms）",fontproperties=font)
    plots[0].text(.02,.04,"从故障时刻计。断路器分闸另加 60 ms。",transform=plots[0].transAxes,fontproperties=font,
                  color="#435e73",fontsize=8)
    plots[1].text(.02,.16,"87L 以两端差流判据动作，横轴为本端电流。\n孤岛用可判读的三相原生点。",transform=plots[1].transAxes,fontproperties=font,
                  color="#435e73",fontsize=8)
    fig.savefig(HERE/"time_current.png",dpi=165)
    plt.close(fig)

if __name__=="__main__":
    experimental=read("t4_native_scan.csv")
    trace=read("t4_trace_verified.csv")
    t1=read("t1_pf_faults.csv")
    t3=read("time_chain.csv")
    paired=numerical_join(experimental,t3)
    assessment=compact_summary(t1,experimental,trace)
    assessment["budget_compared_rows"]=len(paired)
    (HERE/"t4_verification_summary.json").write_text(json.dumps(assessment,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    put("t3_t4_point_comparison.csv",paired)
    with TemporaryDirectory(prefix="T4_Mpl_") as folder:
        os.environ["MPLCONFIGDIR"]=folder
        chart(experimental,trace)
    print(assessment)
