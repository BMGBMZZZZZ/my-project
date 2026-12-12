"""T4 native load-flow and supply-path validation for a proposed critical-board tie."""
import csv
import json
import math
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
STEP5 = ROOT / "outputs/tr4_full_closure_20261211/step5"
sys.path.insert(0, str(STEP5))
from step5_native import (
    BESS, CAPS, Context, ControlledState, FILES, GRID, Interface, PF, REPLAY, SOURCE,
    activate, engine, fixed_control, grid_solve, measure, native_solver, numeric,
    prepared, profiles, put, read, sha, share,
)

SIDES = ("I", "II")
BUS = {side: "BUS_LOAD_10_" + side for side in SIDES}
LOADS = {side: (f"LOAD_{side}_IMPORTANT", f"MOTOR_{side}") for side in SIDES}
EVENTS = {side: "BUSFAULT_" + BUS[side] for side in SIDES}
HANDOVER = ROOT / "TR4_T4_my-project/docs/study/results/pf_handover/T4"
PV = tuple(f"PV_{side}" for side in "ABCD")
LENGTHS = (1., 2.)
PF_TARGET = .95
I_IN_A = 1250.  # Research demand benchmark, not a manufacturer's rating.


def live(obj):
    return not obj.outserv and bool(obj.IsEnergized())


def current_a(obj, end):
    return 1000 * abs(numeric(obj, "m:I:" + end))


def power(o):
    return [numeric(o, "m:P:bus1"), numeric(o, "m:Q:bus1")]


def other(side):
    return "II" if side == "I" else "I"


def graph_proof(state):
    records = {}
    for side in SIDES:
        case = state.events[EVENTS[side]]
        victims = [r for k in ("load", "motor") for r in state.rows[k].values() if r["bus"] == BUS[side]]
        cut = case["breakers_tripped_at_fault"].split()
        edges = []
        for kind, ends in (("line", ("from_bus", "to_bus")), ("transformer", ("hv_bus", "lv_bus"))):
            edges.extend((k, r[ends[0]], r[ends[1]]) for k, r in state.rows[kind].items() if BUS[side] in (r[ends[0]], r[ends[1]]))
        assert BUS[side] == case["dead_bus"]
        assert {r["switch"] for r in victims} <= set(cut)
        assert [r for _, r, _ in edges] == [f"BUS_LOAD_35_{side}"]
        assert all(len([s for s in state.rows["switch"].values() if s["element"] == r.get("load_id", r.get("motor_id"))]) == 1 for r in victims)
        assert "SW_TIE_LOAD_10" in cut
        assert "SW_GEN_" + ("A" if side == "I" else "B") in cut
        records[side] = dict(outage_bus=case["dead_bus"], tripped=cut, lost_devices=victims, attached_original_line_or_trafo=edges,
                             tie=state.rows["switch"]["SW_TIE_LOAD_10"],
                             generation=[r for r in state.rows["synchronous_machine"].values() if r["bus"] == BUS[side]])
    return records


class Transfer:
    def __init__(self, state):
        self.state = state
        self.board = {}
        self.normal = {}
        self.isolators = {}
        equip = state.app.GetProjectFolder("equip")
        self.typ = equip.AddCopy(state.o["LINE_STATION_I"].typ_id, "Review_10kV_Cable_Proxy")
        self.typ.uline = 10.
        for side in SIDES:
            board = self.term("Review_Critical_Board_" + side)
            self.board[side] = board
            source = state.o[BUS[side]]
            self.normal[side] = self.coupler("Review_Normal_" + side, source, board)
            for name in LOADS[side]:
                state.o[name].bus1 = board.CreateObject("StaCubic", name)
            self.isolators[side] = self.term("Review_Tie_Cable_" + side)
        self.tie = {s: self.coupler("Review_Tie_Breaker_" + s, self.board[s], self.isolators[s]) for s in SIDES}
        self.cable = state.grid.CreateObject("ElmLne", "Review_Critical_Load_Tie")
        self.cable.bus1 = self.isolators["I"].CreateObject("StaCubic", "Cable_I")
        self.cable.bus2 = self.isolators["II"].CreateObject("StaCubic", "Cable_II")
        self.cable.typ_id = self.typ
        self.cable.dline = 1.

    def term(self, name):
        result = self.state.grid.CreateObject("ElmTerm", name)
        result.uknom = 10.
        return result

    def coupler(self, name, start, end):
        result = self.state.grid.CreateObject("ElmCoup", name)
        result.bus1 = start.CreateObject("StaCubic", name + "_Source")
        result.bus2 = end.CreateObject("StaCubic", name + "_Load")
        result.on_off = 0
        return result

    def local(self, fault):
        # Faulted normal incomer physically open, independently of original busbar outserv.
        for s in SIDES:
            self.normal[s].on_off = int(s != fault)
            self.tie[s].on_off = 0
            for name in LOADS[s]:
                self.state.o[name].outserv = 0

    def permit(self, fault):
        healthy = other(fault)
        o = self.state.o
        return (not self.normal[fault].on_off and not o["SW_TIE_LOAD_10"].on_off
                and not o[f"SW_TR_MAIN_{fault}_LV"].on_off
                and not live(o[BUS[fault]]) and live(o[BUS[healthy]])
                and self.normal[healthy].on_off and live(self.board[healthy])
                and not live(self.board[fault]) and not self.tie[fault].on_off)

    def connect(self, fault):
        assert self.permit(fault)
        self.tie[other(fault)].on_off = 1
        assert self.permit(fault)
        self.tie[fault].on_off = 1


def adjust_pcc(state, solve, preserve_storage=False):
    caps, bess, grids = fixed_control(state, GRID, {})
    assert len(grids) == 1 and caps
    grid = grids[0]
    pv = {n: state.o[n] for n in PV if live(state.o[n])}
    starts = {n: max(0., numeric(o, "pgini")) for n, o in {**pv, **bess}.items()}
    bess_reduce = {n: v for n, v in starts.items() if n in bess}
    pv_reduce = {n: v for n, v in starts.items() if n in pv}
    assert solve("restore_with_frozen_p_zero_BESS_q")
    frozen = power(grid)
    if preserve_storage:
        return dict(frozen_pq=frozen, final_pq=frozen)
    margin_p, margin_q = .50, .10
    reduction = total_q = 0.
    for _ in range(15):
        p, q = power(grid)
        if p >= margin_p-.002 and abs(q-margin_q) < .002:
            break
        reduction = max(0., min(reduction + margin_p - p, sum(starts.values())))
        change = {**share(min(reduction, sum(bess_reduce.values())), bess_reduce),
                  **share(max(0., reduction - sum(bess_reduce.values())), pv_reduce)}
        for n, o in {**pv, **bess}.items():
            o.pgini = starts[n] - change[n]
        envelopes = {}
        for n, o in bess.items():
            rated = float(state.rows["static_generator"][n]["sn_mva"])
            limit = min(float(state.rows["static_generator"][n]["q_max_mvar"]),
                        math.sqrt(max(0., rated**2 - numeric(o, "pgini")**2)))
            o.q_max = limit/rated
            envelopes[n] = limit
        total_q = max(0., min(total_q + q - margin_q, sum(envelopes.values())))
        for n, value in share(total_q, envelopes).items():
            bess[n].qgini = value
        assert solve("PCC redispatch")
    return dict(frozen_pq=frozen, final_pq=power(grid))


def measurement(model, demand, fault, grid, margin):
    state = model.state
    ordinary = measure(state, demand, False, GRID, heavy=True)
    critical = {}
    for side in SIDES:
        for name in LOADS[side]:
            load = state.o[name]
            critical[name] = dict(p_mw=power(load)[0] if live(load) else 0.,
                                  demand_mw=-demand[name + "_p_mw"],
                                  board=model.board[side].loc_name, energized=live(load))
    branches = {s: current_a(model.normal[s], "bus1") if model.normal[s].on_off else 0. for s in SIDES}
    voltages = {s: numeric(model.board[s], "m:u") if live(model.board[s]) else None for s in SIDES}
    line = dict(i1_a=current_a(model.cable,"bus1"), i2_a=current_a(model.cable,"bus2"),
                loading_pct=numeric(model.cable,"c:loading"),
                r_ohm_per_km=numeric(model.typ,"rline"), x_ohm_per_km=numeric(model.typ,"xline"))
    target = margin["final_pq"] if margin else None
    checks = dict(
        fault_still_isolated=(state.o[BUS[fault]].outserv and not live(state.o[BUS[fault]])
            and not state.o["SW_TIE_LOAD_10"].on_off and not state.o[f"SW_TR_MAIN_{fault}_LV"].on_off
            and not model.normal[fault].on_off),
        all_critical_served=all(r["energized"] and abs(r["p_mw"]-r["demand_mw"])<.01 for r in critical.values()),
        healthy_board_voltage=all(v is not None and .90<=v<=1.10 for v in voltages.values()),
        existing_branches_ok=not ordinary["overloaded_branches"] and not ordinary["low_main_count"] and not ordinary["high_main_count"],
        normal_incomer_1250a=max(branches.values())<=I_IN_A,
        proxy_tie_limit=line["loading_pct"]<=100.,
        bess_limits=(not ordinary["bess_over_s_count"] and all(
            not live(state.o[n]) or 0 <= abs(power(state.o[n])[0]) <= float(state.rows["static_generator"][n]["p_max_mw"])+.001 for n in BESS)),
        pcc_gate=(target[0]>0 and 0<target[1]<math.tan(math.acos(PF_TARGET))*target[0]) if grid
            else not ordinary["pcc_ids"])
    return dict(critical=critical, voltages=voltages, cable=line, normal_incomers_a=branches, 
                readback=ordinary, checks=checks, margin=margin)


def scenario_data(source_rows, profiles_file):
    from step5_native import WINDOWS
    source = []
    official_hourly = read(profiles_file)
    for year in ("Y0001", "Y0010"):
        year_rows = source_rows[year]
        demand_key = lambda row: sum(-row[n+"_p_mw"] for s in SIDES for n in LOADS[s])
        peak = max(year_rows, key=demand_key)["hour"]
        indices = set(range(4302,4305)) | {peak}
        for hour in sorted(indices):
            source.append(("T4-M19", dict(year_rows[hour])))
    for hour in (7674,7675):
        current = dict(source_rows["Y0001"][hour])
        h = official_hourly[hour]
        for side in SIDES:
            current[f"LOAD_{side}_GENERAL_p_mw"] = 0.
        for n in (*PV,"GEN_A","GEN_B",*GRID):
            assert abs(float(h[n+"_p_mw"]))<1e-6 or n in GRID
            current[n+"_p_mw"] = 0.
        active = sum(-current[n+"_p_mw"] for s in SIDES for n in LOADS[s])
        for n in BESS:
            current[n+"_p_mw"] = active/4
        current["source_dg_online"]=False
        current["source_bess_online"]=True
        source.append(("T4-M21", current))
    return source


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    source_rows, _ = profiles()
    references=(*FILES, *(HANDOVER / f"build/{name}.csv" for name in ("switch","line","transformer","load","motor","synchronous_machine")))
    before={str(p.relative_to(ROOT)):sha(p) for p in references}
    details=[]
    stages=[]
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="TR4_Critical_Transfer_")).resolve())
        project,_=activate(app)
        ctx=Context("pkg3", Interface(REPLAY), app)
        state=ControlledState(ctx)
        proof=graph_proof(state)
        modes={d["mode_id"]:d for d in ctx.read("modes.csv")}
        source=scenario_data(source_rows,FILES[2])
        with (HERE/"native_issues.jsonl").open("w",encoding="utf-8") as issues:
            for mode,row in source:
                for fault in SIDES:
                    ident=dict(mode=mode,year=row["series"],hour=row["hour"],fault=fault)
                    prepared(state,modes[mode],row,EVENTS[fault])
                    solve,_=native_solver(state,pf,issues,ident)
                    assert solve("official wiring after busbar fault"), ident
                    actual_lost=[n for s in SIDES for n in LOADS[s] if not live(state.o[n])]
                    assert actual_lost==list(LOADS[fault])
                    assert not live(state.o[BUS[fault]])
                    stages.append(dict(**ident,stage="official_wiring_isolated",critical_unserved=actual_lost,
                                       lost_total=measure(state,row,False,GRID)["unsupplied_load_mw"]))
            model=Transfer(state)
            for mode,row in source:
                for fault in SIDES:
                    for distance in LENGTHS:
                        ident=dict(mode=mode,year=row["series"],hour=row["hour"],fault=fault,length_km=distance)
                        grid=mode=="T4-M19"
                        app.ResetCalculation()
                        prepared(state,modes[mode],row,EVENTS[fault])
                        model.local(fault)
                        model.cable.dline=distance
                        solve,calls=native_solver(state,pf,issues,ident)
                        assert solve("proposed boards, both tie breakers open")
                        assert not live(model.board[fault])
                        model.normal[fault].on_off=1
                        assert not model.permit(fault) # Auxiliary contact stuck closed, reject.
                        model.normal[fault].on_off=0
                        state.o["SW_TIE_LOAD_10"].on_off=1
                        assert not model.permit(fault) # Old main bus tie not verified open, reject.
                        state.o["SW_TIE_LOAD_10"].on_off=0
                        assert not live(state.o[BUS[fault]]) and live(state.o[BUS[other(fault)]])
                        assert solve("before tie close after interlock negative checks"), ident
                        model.connect(fault)
                        margin=adjust_pcc(state,solve) if grid else None
                        if not grid:
                            assert solve("island transfer restored"), ident
                        result=measurement(model,row,fault,grid,margin)
                        print(ident, result["checks"], flush=True)
                        details.append(dict(**ident, **result, commands=len(calls)))
                        put(HERE/"transfer_readback.json", dict(source_sha256=before, physical_path=proof, baseline=stages, cases=details))
            # Export one energized study state after transfer. The source stays untouched.
            app.ResetCalculation()
            scenario=app.GetActiveScenario()
            assert scenario and scenario.Save() in (0,None)
            app.WriteChangesToDb()
            assert project.Deactivate()==0
            command=app.GetCurrentUser().CreateObject("ComPfdexport","T4_transfer_research_copy")
            command.g_objects=[project]
            command.g_file=str(HERE/"T4_Critical_Transfer_Study.pfd")
            command.exportCurrentState=1
            command.exportExternalFiles=1
            assert command.Execute()==0
    assert all(sha(ROOT/name)==value for name,value in before.items())
    summary=[]
    for r in details:
        summary.append({k:r[k] for k in ("mode","year","hour","fault","length_km")} | dict(
            min_board_pu=min(r["voltages"].values()), max_board_pu=max(r["voltages"].values()),
            tie_current_a=max(r["cable"]["i1_a"],r["cable"]["i2_a"]), tie_load_pct=r["cable"]["loading_pct"],
            healthy_normal_incomer_a=max(r["normal_incomers_a"].values()),
            healthy_trafo_pct=r["readback"][f"TR_MAIN_{other(r['fault'])}_load_pct"],
            pcc_p_mw=r["readback"]["pcc_p_mw"],pcc_q_mvar=r["readback"]["pcc_q_mvar"],
            critical_mw=sum(entry["p_mw"] for entry in r["critical"].values()),
            remaining_unserved_mw=r["readback"]["unsupplied_load_mw"],
            all_gates=all(r["checks"].values()),failed=";".join(k for k,v in r["checks"].items() if not v)))
    with (HERE/"transfer_results.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(summary[0]))
        writer.writeheader()
        writer.writerows(summary)
    print("Transfer summary",len(details),sum(r["all_gates"] for r in summary),flush=True)


if __name__=="__main__":
    main()

