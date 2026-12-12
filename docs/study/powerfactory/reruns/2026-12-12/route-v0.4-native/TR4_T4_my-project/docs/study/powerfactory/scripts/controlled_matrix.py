"""Run and export identified native contingency cases."""
from controlled_interface import PF
import csv
import json
import math
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from controlled_state import ControlledState, require
from controlled_contingencies import Contingencies


def calculate(ctx,args):
    out=Path(ctx.exports)
    state=ControlledState(ctx)
    modes=ctx.read("modes.csv")
    sections=ctx.read("sections.csv")
    filters=set(args)
    selected_modes=[r for r in modes if not any(x.startswith("T4-") for x in filters) or r["mode_id"] in filters]
    selected_sections=[r for r in sections if not any(x.startswith("S") for x in filters) or r["section_id"] in filters]
    from pkg2_contingency import EXPORTS, limit_bands, write_violations
    limits=limit_bands(ctx)
    counts=Counter()
    types=("cases","bus","branch","controls","violations")
    def output(key,data,writers,converged=True):
        writers["cases"].writerow(dict(**key,converged=int(converged),**{k:data.get(k,"NA") for k in ("loss_mw","grid_p_mw","grid_q_mvar")}))
        for kind,ids,keyname,field in (
            ("bus",state.ids["bus"],"bus_id","vm_pu"),
            ("branch",state.ids["line"]+state.ids["transformer"],"branch_id","loading_percent")
        ):
            for oid in ids:
                val=data.get(kind,{}).get(oid)
                writers[kind].writerow(dict(key,**{keyname:oid,field:"NA" if val is None else val}))
        for typ,quantity,ids in (("taps","tap_pos",state.ids["transformer"]),("shunts","steps",state.ids["shunt"])):
            for oid in ids:
                val=data.get(typ,{}).get(oid)
                writers["controls"].writerow(dict(key,element_id=oid,quantity=quantity,value="NA" if val is None else val))
        if converged:
            write_violations(writers["violations"],{"section_id":key["section_id"],"mode_id":key["mode_id"]},key["event_id"],
                             data["bus"],data["branch"],limits,state.ids)
        counts["exported_cells"]+=1
        counts["converged_cells"]+=int(converged)
    try:
        with ExitStack() as stack:
            writers={}
            for typ in types:
                f,writers[typ]=ctx.writer(EXPORTS[typ])
                stack.enter_context(f)
            ledger=stack.enter_context((out/"native_cases.jsonl").open("w",encoding="utf8"))
            replays=stack.enter_context((out/"remedial_replay.jsonl").open("w",encoding="utf8"))
            print(out,flush=True)
            for mode in selected_modes:
                ca=None
                for section in selected_sections:
                    key=dict(mode_id=mode["mode_id"],section_id=section["section_id"])
                    state.prepare(mode,section)
                    ok=state.solve()
                    base=state.snapshot() if ok else {}
                    ledger.write(json.dumps(dict(**key,kind="base",diagnostic=state.last,controls=base),ensure_ascii=False)+"\n")
                    output(dict(key,event_id="NONE"),base,writers,ok)
                    if ok:
                        if ca is None:
                            ca=Contingencies(state,mode)
                        native=ca.execute()
                    else:
                        native={"rc":None,"messages":["base load flow failed"],"cases":{},"missing_ids":list(state.events.keys()-{"NONE"})}
                    audit={k:v for k,v in native.items() if k!="cases"}
                    if native["cases"]:
                        audit["cases"]=native["cases"]
                    ledger.write(json.dumps(dict(**key,kind="contingency",diagnostic=audit),ensure_ascii=False)+"\n")
                    ledger.flush()
                    for eid in state.events:
                        if eid=="NONE":
                            continue
                        result=native["cases"].get(eid,{})
                        valid=result.get("converged",False)
                        channels=result.get("channels",{})
                        buses={b:channels.get(b,{}).get(PF["measured_voltage"]) for b in state.ids["bus"]}
                        branches=state.ids["line"]+state.ids["transformer"]
                        ld={b:channels.get(b,{}).get(PF["measured_loading"]) for b in branches}
                        taps={b:channels.get(b,{}).get(PF["solved_tap"]) for b in state.ids["transformer"]}
                        caps={b:channels.get(b,{}).get(PF["solved_shunt_steps"]) for b in state.ids["shunt"]}
                        losses=[channels.get(b,{}).get(PF["measured_active_loss"]) for b in branches if ld[b] is not None]
                        grid=[x for x in state.actions[mode["mode_id"],eid][0]["references_after"].split(";") if x.startswith("GRID_")]
                        data=dict(bus=buses,branch=ld,taps=taps,shunts=caps)
                        if losses and all(v is not None for v in losses):
                            data["loss_mw"]=math.fsum(losses)
                        for k,a in (("grid_p_mw",PF["measured_active_at_first_end"]),("grid_q_mvar",PF["measured_reactive_at_first_end"])):
                            values=[channels.get(b,{}).get(a) for b in grid]
                            if valid and all(v is not None for v in values):
                                data[k]=sum(values)
                        per=state.actions[mode["mode_id"],eid]
                        reference_changed=per[0]["references_after"]!=mode["references"]
                        corrective=(state.events[eid]["kind"]=="bus" or reference_changed or not valid)
                        if ok and corrective:
                            # PF contingency results keep the pre-event voltage-reference and
                            # station-controller memberships. Explicitly configure the handover
                            # final roles and solve that same named state with native AC LDF.
                            state.prepare(mode,section,eid)
                            replay_ok=state.solve()
                            replay=state.snapshot() if replay_ok else {}
                            intersections=[abs(v-replay["bus"][b]) for b,v in buses.items()
                                           if replay_ok and v is not None and replay["bus"].get(b) is not None]
                            replays.write(json.dumps(dict(**key,event_id=eid,ca_converged=valid,
                                observed_case_id=eid in native["cases"],reference_changed=reference_changed,
                                max_common_voltage_difference_pu=max(intersections,default=None),
                                native_ldf=state.last,closed_reference_sources=(
                                    {g:replay["source"].get(g) for g in state.last["references"]} if replay_ok else {}),
                                origin="post_actions.csv controlled ComLdf"),
                                ensure_ascii=False)+"\n")
                            counts["explicit_post_action_solutions"]+=int(replay_ok)
                            data,valid=replay,replay_ok
                        output(dict(key,event_id=eid),data,writers,valid)
                    print(key,counts,flush=True)
    finally:
        state.close()
        (out/"scope.json").write_text(json.dumps(dict(modes=[r["mode_id"] for r in selected_modes],
            sections=[r["section_id"] for r in selected_sections],events=list(state.events),counts=counts),indent=2),encoding="utf8")
