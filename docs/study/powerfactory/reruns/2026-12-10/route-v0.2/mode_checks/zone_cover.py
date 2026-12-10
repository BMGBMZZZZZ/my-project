"""Exhaustively test common setting groups for shared, individually feasible scalar windows."""
import csv
import itertools
import json
from pathlib import Path

HERE=Path(__file__).resolve().parent


def read(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def extract():
    s2={}
    first=[r for r in read(HERE.parent/"scheme2/windows.csv") if r["variant"]=="drawing2_direct"]
    for row in first:
        row["state"]="I01"
    for r in first+read(HERE.parent/"scheme2/mode_windows.csv"):
        if r["lo"] and r["hi"]:
            key=(r["relay"],r["formula"],r["unit"])
            mode=s2.setdefault(r["state"],{})
            assert key not in mode
            mode[key]=(float(r["lo"]),float(r["hi"]))
    s7={}
    for r in read(HERE/"s7_all_functions.csv"):
        if r["status"] not in ("nonempty","empty"):
            continue
        mode=s7.setdefault(r["state"],{})
        key=(r["relay"],r["formula"],r["function"],r["unit"])
        assert key not in mode
        mode[key]=(float(r["lower"]),float(r["upper"]))
    return {"S2":s2, "S7":s7}


def solve(windows):
    states=list(windows)
    common=set.intersection(*(set(x) for x in windows.values()))
    valid=sorted(k for k in common if all(windows[s][k][0]<=windows[s][k][1] for s in states))
    failures={s:sum(a>b for a,b in windows[s].values()) for s in states}
    successful=[]
    examined=0
    # Canonical group labels by first appearance enumerate each partition once.
    for groups in itertools.product(range(len(states)),repeat=len(states)):
        if groups[0] or any(groups[i]>max(groups[:i])+1 for i in range(1,len(groups))):
            continue
        examined+=1
        members=[[s for i,s in enumerate(states) if groups[i]==group] for group in range(max(groups)+1)]
        if all(max(windows[s][k][0] for s in group)<=min(windows[s][k][1] for s in group)
               for group in members for k in valid):
            successful.append(members)
    best=min(successful,key=len)
    bands=[]
    for number,group in enumerate(best,1):
        for k in valid:
            bands.append(dict(group=number,states="|".join(group),setting="|".join(k),
                lower=max(windows[s][k][0] for s in group),upper=min(windows[s][k][1] for s in group)))
    return dict(states=states,partitions_tested=examined,common_numeric_functions=len(common),
        individually_feasible_in_every_state=len(valid),single_state_empty_windows=failures,
        minimum_groups_for_feasible_subset=len(best),example_partition=best),bands


def main():
    summaries={}
    bands=[]
    for scheme,windows in extract().items():
        summary,subset=solve(windows)
        summaries[scheme]=summary
        bands.extend(dict(scheme=scheme,**r) for r in subset)
    assert summaries["S2"]["partitions_tested"]==52 and summaries["S7"]["partitions_tested"]==15
    (HERE/"zone_cover.json").write_text(json.dumps(summaries,ensure_ascii=False,indent=2),encoding="utf8")
    with (HERE/"zone_cover_bands.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(bands[0]))
        w.writeheader()
        w.writerows(bands)


if __name__=="__main__":
    main()
