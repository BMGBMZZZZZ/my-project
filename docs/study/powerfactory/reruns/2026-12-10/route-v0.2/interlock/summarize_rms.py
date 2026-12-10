"""Verify two-sided phasor KCL, mechanical response, and contiguous current pickup intervals."""
import csv
import json
import hashlib
import math
from pathlib import Path
import sys
from collections import defaultdict


def pickup(samples, close_time, threshold=1.210):
    spans=[]
    high=None
    previous=(close_time,0.)
    for time,current in samples:
        a,ia=previous
        if ia<=threshold<current:
            crossing=a+(time-a)*(threshold-ia)/(current-ia)
            high=(crossing,a,time)
        if ia>threshold>=current:
            crossing=a+(time-a)*(threshold-ia)/(current-ia)
            spans.append((high[0],crossing,max(0,a-high[2]),time-high[1],False))
            high=None
        previous=(time,current)
    if high:
        spans.append((high[0],samples[-1][0],samples[-1][0]-high[2],None,True))
    return spans


def main(folder):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    path=folder/"exports/traces.csv"
    ledger=json.loads((folder/"execution.json").read_text(encoding="utf8"))
    assert ledger["outputs"]["traces.csv"]==hashlib.sha256(path.read_bytes()).hexdigest() and ledger["source_intact"]
    diary=json.loads((folder/"exports/run.json").read_text(encoding="utf8"))
    assert all(s["init_rc"]==s["sim_rc"]==0 for s in diary["studies"])
    keyed=defaultdict(list)
    with path.open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            r={k:float(v) for k,v in row.items()}
            keyed[r["tag_s"],r["torque_exponent"]].append(r)
    close_time=diary.get("close_time_s",0.7)
    suffix="_long_gap" if close_time>1 else ("_mid_gap" if close_time>0.8 else "")
    assert len(keyed)==(1 if suffix else 4)
    report=[]
    fig,axes=plt.subplots(3,1,figsize=(9.4,7.8),sharex=True,constrained_layout=True)
    for (tag,n),rows in sorted(keyed.items()):
        end=rows[-1]
        assert abs(end["time_s"]-6)<1e-9
        max_step=max(b["time_s"]-a["time_s"] for a,b in zip(rows,rows[1:]))
        assert max_step<=.00501
        post=[r for r in rows if r["tie_closed"]]
        max_residual=max(r["tie_current_residual_ka"] for r in post)
        assert max_residual<.0002, max_residual
        intervals=pickup([(r["time_s"],r["receiving_tie_ka"]) for r in post],close_time)
        worst=max(intervals,key=lambda x:x[1]-x[0],default=(0.,0.,0.,0.,False))
        speed0=rows[0]["motor_speed_pu"]
        min_speed=min(r["motor_speed_pu"] for r in rows)
        assert speed0-min_speed>0.02,("speed lacks physical coastdown",tag,n,speed0,min_speed)
        J=next(e["initial_inputs"]["J"]["value"] for e in diary["studies"] if e["tag"]==tag and e["mdmex"]==n)
        assert J and math.isfinite(J)
        report.append(dict(tag_s=tag,torque_exponent=n,J_kgm2=J,rows=len(rows),max_step_s=max_step,max_two_sided_diff_ka=max_residual,
              initial_speed_pu=speed0,preclose_speed_pu=[r for r in rows if r["time_s"]<=close_time+1e-9][-1]["motor_speed_pu"],
              min_speed_pu=min_speed,final_speed_pu=end["motor_speed_pu"],min_voltage_postclose_pu=min(r["receiving_U_pu"] for r in post),
              max_current_postclose_ka=max(r["receiving_tie_ka"] for r in post),final_current_ka=end["receiving_tie_ka"],
              pickup_intervals=intervals,longest_pickup_s=worst[1]-worst[0],duration_lower_s=worst[2],duration_upper_s=worst[3],right_censored=worst[4]))
        label=f"Ta = {tag:.0f} s, "+("constant torque" if n==0 else "quadratic torque")
        time=[r["time_s"] for r in rows]
        for ax,field in zip(axes,("receiving_U_pu","receiving_tie_ka","motor_speed_pu")):
            ax.plot(time,[r[field] for r in rows],lw=1.55,label=label,alpha=.88)
    for ax,ylabel in zip(axes,("Section I voltage (p.u.)","Tie current (kA)","Motor I speed (p.u.)")):
        ax.set_ylabel(ylabel)
        ax.grid(alpha=.18)
        ax.axvline(.2,color="#71717a",ls=":",lw=.9)
        ax.axvline(close_time,color="#71717a",ls=":",lw=.9)
        ax.set_xlim(0,6)
    axes[1].axhline(1.210,label="1.210 kA pickup",color="#9f1239",ls="--",lw=1.1)
    axes[0].legend(loc="lower right",ncol=2,fontsize=8)
    axes[1].legend(handles=[axes[1].lines[-1]],loc="upper right",fontsize=8)
    axes[2].set_xlabel("Time (s)")
    fig.suptitle(f"S003 / M19   |   Incomer I opens at 0.20 s, 10 kV tie closes at {close_time:.2f} s")
    dest=Path(__file__).resolve().parent
    fig.savefig(dest/f"ats_rms_curves{suffix}.png",dpi=180)
    with (dest/f"rms_summary{suffix}.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(report[0]))
        writer.writeheader()
        writer.writerows(report)
    (dest/f"rms_summary{suffix}.json").write_text(json.dumps({"run":folder.name,"studies":report},ensure_ascii=False,indent=2),encoding="utf8")
    for r in report:
        print(r)

if __name__=="__main__":
    main(Path(sys.argv[1]))


