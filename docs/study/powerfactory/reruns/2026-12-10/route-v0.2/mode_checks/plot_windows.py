"""Plot the lower and upper phase-overcurrent bounds on the rewired S7 feeders."""
import csv
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.font_manager import fontManager

HERE=Path(__file__).resolve().parent
installed = {font.name for font in fontManager.ttflist}
choices = ["Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans SC", "SimHei", "PingFang SC"]
font_name = next((name for name in choices if name in installed), None)
if font_name is None:
    raise RuntimeError("Install a Chinese font such as Noto Sans CJK SC before plotting")
plt.rcParams["font.family"] = font_name
plt.rcParams["axes.unicode_minus"]=False
with (HERE.parent/"scheme7/windows.csv").open(encoding="utf-8-sig",newline="") as f:
    records={(r["state"],r["relay"]):r for r in csv.DictReader(f) if r["layout"]=="drawing_5_2_7"}
rows=[("I01_2ESS","母联合，两台储能"),("I01_ES2","母联合，仅 ES2"),("Iopen_ES2","母联分，仅 ES2")]
fig,axes=plt.subplots(1,2,figsize=(10.2,4.5),sharey=True)
fig.subplots_adjust(left=.19,right=.965,top=.74,bottom=.24,wspace=.23)
fig.suptitle("7 号方案　孤岛运行下的馈线过流Ⅲ段窗口",x=.055,ha="left",fontsize=16,y=.97)
fig.text(.055,.855,"● 避开负荷的下限　　　 × 末端两相故障的灵敏度上限　　　 单位为一次电流 A",fontsize=10)
for ax,(relay,title) in zip(axes,[("FX1","下游馈线  FX1"),("LF1","上游馈线  LF1")]):
    for y,(state,_) in enumerate(rows):
        r=records[state,relay]
        lo,hi=float(r["lower_A"]),float(r["upper_A"])
        color="#176859" if lo<=hi else "#aa442e"
        ax.plot([lo,hi],[y,y],color=color,lw=3,solid_capstyle="round")
        ax.scatter(lo,y,color="#273c50",s=28,zorder=3)
        ax.scatter(hi,y,color=color,s=42,marker="x",zorder=3)
        for val in [lo,hi]:
            ax.annotate(f"{val:.0f}",(val,y),xytext=(0,9),textcoords="offset points",ha="center",fontsize=9)
    ax.set_title(title,fontsize=12)
    ax.set(xlim=(120,510),ylim=(2.45,-.55),xticks=[150,250,350,450])
    ax.set_yticks(range(3),labels=[name for _,name in rows])
    ax.tick_params(length=0,labelsize=9,pad=6)
    ax.grid(axis="x",color="#d6dadd",lw=.7)
    ax.set_axisbelow(True)
    for side in ax.spines.values():
        side.set_visible(False)
fig.text(.055,.112,"绿色表示下限≤上限。红色表示无可选动作值。仅 ES2 和母联分位时仍以正常孤网全年负荷上界比较。",fontsize=9)
fig.text(.055,.047,"图 5.2-7 接线，PCC 断开、柴油机和光伏退出。保护灵敏系数取 1.5，数值取整显示。",fontsize=9,color="#495a68")
fig.savefig(HERE/"s7_feeder_windows.png",dpi=170,facecolor="white")
plt.close(fig)
