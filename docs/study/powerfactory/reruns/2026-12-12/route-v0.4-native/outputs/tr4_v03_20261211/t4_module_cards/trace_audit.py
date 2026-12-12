"""Identify native switch operation by matching device and switch time in each trace step."""
from pathlib import Path
import csv
import json
from collections import Counter

ROOT=Path(__file__).resolve().parent
NAMES={"LOAD_I_IMPORTANT":"50_LOAD_I_IMPORTANT","LOAD_I_GENERAL":"50_LOAD_I_GENERAL",
       "87_new":"87L_new","87_load":"87L_load","67_new":"67_new","67_load":"67_load"}
BREAKERS={"LOAD_I_IMPORTANT":"CB_LOAD_I_IMPORTANT","LOAD_I_GENERAL":"CB_LOAD_I_GENERAL",
          "87_new":"CB_ST35_NEW","87_load":"CB_ST35_LOAD","67_new":"CB_ST35_NEW","67_load":"CB_ST35_LOAD"}

def switch_confirmed(steps, relay, breaker):
    """GetTrippedDevices includes devices with blocked breakers. Qualify by GetSwitchTime."""
    for step in steps:
        response=step.get("relay",{}).get(relay,{})
        time=step.get("at_s")
        breaker_time=response.get("switches",{}).get(breaker)
        if response.get("tripped") and time is not None and breaker_time is not None and abs(breaker_time-time)<1e-5:
            if breaker in step.get("closed",{}) and step["closed"][breaker]:
                raise ValueError(f"{relay} {breaker} at {time}: switch readback disagrees")
            return time
    return None

def flat_table(data):
    for item in data:
        rec={k:v for k,v in item.items() if k!="trace"}
        raw=item["trace"]
        ini=raw.get("initial",{})
        steps=raw.get("steps",[])
        for tag,name in NAMES.items():
            cb=BREAKERS[tag]
            started=ini.get(name,{})
            time=switch_confirmed(steps,name,cb)
            tripped_at=next((s["at_s"] for s in steps if s.get("relay",{}).get(name,{}).get("tripped")),None)
            blocked=raw.get("blocked",[])==[cb,1]
            assert not blocked or time is None
            want=(.20 if rec["mode"]=="M21" else .30) if tag.startswith("LOAD") else .03 if tag.startswith("87") else .60 if rec["mode"]=="M21" else .90
            warnings=len(raw.get("begin",{}).get("warnings",[]))+sum(len(s["output"]["warnings"]) for s in steps)
            yield dict(**rec,relay=tag,native_code=raw.get("code"),warnings=warnings,
                started=int(started.get("started",False)),native_relay_s=started.get("device_time_s"),
                native_prospective_switch_s=started.get("switches",{}).get(cb),
                trace_switch_confirmed_s=time, device_list_trip_step_s=tripped_at,
                breaker_blocked=int(blocked),t3_relay_s=want,t3_open_s=want+.06,
                delta_open_ms=(time-want-.06)*1000 if time is not None else None)

if __name__=="__main__":
    data=json.loads((ROOT/"t4_trace_commands.json").read_text(encoding="utf-8"))
    rows=list(flat_table(data))
    with (ROOT/"t4_trace_verified.csv").open("w",encoding="utf-8-sig",newline="") as h:
        output=csv.DictWriter(h,fieldnames=list(rows[0]))
        output.writeheader()
        output.writerows(rows)
    proof=[r for r in rows if r["breaker_blocked"]]
    assert proof and not any(r["trace_switch_confirmed_s"] is not None for r in proof)
    print(len(data),"trace cases, blocked relay/CB records",len(proof),
          "breaker trip steps",sum(r["trace_switch_confirmed_s"] is not None for r in rows))
