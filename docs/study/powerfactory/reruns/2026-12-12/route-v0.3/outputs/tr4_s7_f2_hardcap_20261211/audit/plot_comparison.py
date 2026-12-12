"""Plot matched PF sample traces without aligning by interpolation."""
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.font_manager import FontProperties
from matplotlib.lines import Line2D
from matplotlib.ticker import MultipleLocator

FONT_PATH=Path("C:/Windows/Fonts/msyh.ttc")
FONT=FontProperties(fname=FONT_PATH) if FONT_PATH.is_file() else FontProperties()
TITLES={
    "LL_main":"两相 · LF2 主保护", "LL_backup":"两相 · BC10 后备",
    "LLG_main":"两相接地 · LF2 主保护", "LLG_backup":"两相接地 · BC10 后备",
}
INK="#183241"
MUTED="#536A76"
BLUE="#136FAB"
GREEN="#00836B"
PURPLE="#7942A1"
OLD="#9A4B28"
LIMIT="#C52A34"
ACTION="#424C57"


def trace(data):
    result, rows, active = data
    t0=result["fault_at_s"]
    return ([(row.t-t0)*1000 for row in rows], [(row.t-t0)*1000 for row in active])


def draw(output, limit_A, cases):
    fig,axes=plt.subplots(len(cases),3,figsize=(16,2.8*len(cases)+1.1),squeeze=False)
    fig.patch.set_facecolor("white")
    fig.suptitle("7 号单 ES2｜F2 首点电流、保护分位与电压恢复　·　PowerFactory RMS",
                 fontproperties=FONT,fontsize=19,color=INK,ha="left",x=.065,y=.98)
    fig.text(.065,.945,"原始求解点直接叠绘，时间以 F2 故障投入为零点。曲线仅连接采样点，不作区间或 EMT 断言。",
             color=MUTED,fontsize=10,fontproperties=FONT,ha="left")
    for row_index, (label,datasets) in enumerate(cases.items()):
        older,newer=datasets
        before,before_rows,before_active=older
        after,after_rows,after_active=newer
        before_ms,before_fault_ms=trace(older)
        after_ms,after_fault_ms=trace(newer)
        old_peak=max(r.currents_A[i] for r in before_active for i in range(3))
        after_open=after["observed_open_offset_ms"]
        after_trip=after["observed_trip_offset_ms"]
        a,b,c=axes[row_index]
        for grid in (a,b,c):
            grid.grid(axis="y",color="#DDE7EC",linewidth=.8)
            for spine in ("top","right"):
                grid.spines[spine].set_visible(False)
            for spine in ("left","bottom"):
                grid.spines[spine].set_color("#9DAEB8")
            grid.tick_params(colors=MUTED,labelsize=8)
            grid.set_facecolor("#FCFDFE")
        a.set_title(TITLES[label]+"｜首 10 ms",loc="left",color=INK,fontproperties=FONT,fontsize=12)
        b.set_title("F2 故障窗及原生动作",loc="left",color=INK,fontproperties=FONT,fontsize=12)
        c.set_title("分位后母线恢复",loc="left",color=INK,fontproperties=FONT,fontsize=12)
        for grid in (a,b):
            grid.plot(before_fault_ms,[max(x.currents_A) for x in before_active],
                      color=OLD,linestyle="--",linewidth=1.3)
            grid.axhline(limit_A,color=LIMIT,linestyle=":",linewidth=.9)
            grid.set_ylabel("相电流 (A)",fontproperties=FONT,color=MUTED,fontsize=9)
            grid.set_xlabel("故障后时间 (ms)",fontproperties=FONT,color=MUTED,fontsize=9)
        for n,color in enumerate((BLUE,GREEN,PURPLE)):
            a.plot(after_fault_ms,[sample.currents_A[n] for sample in after_active],linewidth=1.25,color=color)
        b.plot(after_fault_ms,[max(x.currents_A) for x in after_active],linewidth=1.4,color=BLUE)
        a.set_xlim(-.05,10)
        a.xaxis.set_major_locator(MultipleLocator(2))
        b.set_xlim(0,after_open+75)
        b.axvline(after_open,color=ACTION,linestyle="--",linewidth=1)
        if after_trip is not None:
            b.axvline(after_trip,color=MUTED,linestyle=":",linewidth=1)
            b.text(after_trip,old_peak*.92,f"{after_trip:.0f} 跳令",fontsize=8,ha="right",color=MUTED,fontproperties=FONT)
        b.text(after_open,old_peak*.92,f"{after_open:.0f} 分位",fontsize=8,ha="left",color=ACTION,fontproperties=FONT)
        c.plot(before_ms,[row.l1_pu for row in before_rows],color=OLD,linestyle="--",linewidth=1.5)
        c.plot(after_ms,[row.l1_pu for row in after_rows],color=BLUE,linewidth=1.5)
        c.plot(after_ms,[row.l2_pu for row in after_rows],color=GREEN,linewidth=1.25)
        c.plot(after_ms,[row.f2_pu for row in after_rows],color=PURPLE,linewidth=1.25)
        c.axvline(after_open,color=ACTION,linestyle="--",linewidth=1)
        c.set_ylim(0,1.27)
        c.set_xlim(after_open-20,min(1900,after_open+550))
        c.set_ylabel("正序电压 (p.u.)",fontproperties=FONT,color=MUTED,fontsize=9)
        c.set_xlabel("故障后时间 (ms)",fontproperties=FONT,color=MUTED,fontsize=9)
        if row_index==len(cases)-1:
            a.legend([Line2D([],[],color=color,linestyle=style) for color,style in
                      ((OLD,"--"),(BLUE,"-"),(GREEN,"-"),(PURPLE,"-"))],
                     ["原最大相","修正 A","修正 B","修正 C"],
                     loc="upper center",bbox_to_anchor=(.5,-.20),ncol=2,frameon=False,prop=FONT)
            b.legend([Line2D([],[],color=color,linestyle=style) for color,style in
                      ((OLD,"--"),(BLUE,"-"),(LIMIT,":"))],
                     ["原最大相","修正最大相","1.1 In"],
                     loc="upper center",bbox_to_anchor=(.5,-.20),ncol=3,frameon=False,prop=FONT)
            c.legend([Line2D([],[],color=color,linestyle=style) for color,style in
                      ((OLD,"--"),(BLUE,"-"),(GREEN,"-"),(PURPLE,"-"))],
                     ["原 L1","修正 L1","修正 L2","修正 F2"],
                     loc="upper center",bbox_to_anchor=(.5,-.20),ncol=2,frameon=False,prop=FONT)
    fig.subplots_adjust(left=.067,right=.982,top=.898,bottom=.103,wspace=.25,hspace=.7)
    fig.savefig(output/"原PF与修正模型波形对照.png",dpi=155,bbox_inches="tight",pad_inches=.21)
    plt.close(fig)
