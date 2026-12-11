"""Native T4 RMS on the delivered project copy, with A1/B1 on all four PCS ports."""

import argparse
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from native_support import (
    WEEK1, create_block, execute, fault, initialize_group, load_module, read_csv, reset_events,
    run_rms, settling, switch, template, turn_on_gfm, write_csv, write_json,
)

ON = 0.5
PCC = "GRID_35_MINE"
PCS = ("BESS_A", "BESS_B", "BESS_C", "BESS_D")
SITES = ("BUS_NEW_35_I", "BUS_NEW_35_II", "BUS_LOAD_35_I", "BUS_LOAD_35_II",
         "BUS_LOAD_10_I", "BUS_LOAD_10_II")
CAPS = ("CAP_NEW_I", "CAP_LOAD_I", "CAP_NEW_II", "CAP_LOAD_II")


def inputs(workspace, ctx, state, kind):
    strict = read_csv(WEEK1 / "d4_cap_rule/annual_strict.csv")
    if kind in ("s007", "grid_fault", "motor_start", "motor_staged"):
        section_id = "S007" if kind == "s007" else "S006"
        mode = "T4-M21"
        section, = [row for row in ctx.read("sections.csv") if row["section_id"] == section_id]
        state.prepare(next(row for row in ctx.read("modes.csv") if row["mode_id"] == mode), section)
        prior = workspace / "outputs/tr4_week1/source/verified_route_v02/qcircle/matrix_native/exports/bess_power.csv"
        pq = {r["source"]: (float(r["p_mw"]), float(r["q_mvar"]))
              for r in read_csv(prior) if (r["mode_id"], r["section_id"], r["event_id"]) == (mode, section_id, "NONE")}
        assert set(pq) == set(PCS)
        if not state.solve():
            raise RuntimeError(f"Delivered T4 base case could not solve: {state.last}")
        base = state.snapshot()
        caps = {name: base["shunts"].get(name) or 0 for name in CAPS}
        taps = base["taps"]
        audit = {"mode": mode, "section": section_id, "archived_pcs_pq_mw_mvar": pq}
    else:
        ranked = min(strict, key=lambda row: abs(float(row["pcc_p_mw"]))) if kind == "planned" else max(
            strict, key=lambda row: float(row["pcc_p_mw"]))
        hour = ranked["hour"]
        section, = [row for row in ctx.read("hourly/element_p_y0001.csv") if row["hour"] == hour]
        mode = section["mode_id"]
        assert mode == "T4-M19"
        section = {**section, "section_id": f"Y0001_H{int(hour):04}"}
        state.prepare(next(row for row in ctx.read("modes.csv") if row["mode_id"] == mode), section)
        pcc_q = float(ranked["pcc_q_mvar"])
        pq = {name: (float(section[name + "_p_mw"]), 0.0) for name in PCS}
        caps = {name: int(ranked[name]) for name in CAPS}
        taps = {}
        audit = {"mode": mode, "section": section["section_id"], "hour": int(hour), "timestamp": ranked["timestamp"],
                 "annual_pcc_p_mw": float(ranked["pcc_p_mw"]), "annual_pcc_q_mvar": pcc_q}
    return pq, caps, taps, audit


def prepare_sources(app, state, mode, kind, pq, caps, taps):
    from controlled_interface import PF
    for obj in [*state.secondary.values(), *state.sharing.values()]:
        obj.outserv = 1
    state.ldf.iopt_apdist = 0
    state.ldf.iopt_asht = 0
    for tag, n in caps.items():
        state.o[tag].ncapa = n
    for tag, n in taps.items():
        if n is not None and state.rows["transformer"][tag]["oltc"] == "1":
            state.o[tag].nntap = n
    if taps:
        state.ldf.iopt_at = 0
    ref = "BESS_B" if kind == "s007" else "BESS_A"
    stock = template(app)
    block = create_block(app)
    units = {}
    for name in PCS:
        obj = state.o[name]
        slack = name == ref
        obj.pgini, obj.qgini = pq[name]
        obj.ip_ctrl, obj.av_mode = int(slack), ("constv" if slack else "constq")
        units[name] = turn_on_gfm(app, state.grid, stock, block, obj, name)
    assert state.ldf.HasAttribute(PF["active_balance"])
    return block, units


def select_channels(state, units, kind):
    channels = [(state.o[b], "m:u", b + "_u_pu") for b in SITES]
    if kind in ("planned", "unplanned"):
        utility = state.o[PCC]
        upstream = utility.bus1.GetParent()
        local = state.o["SW_PCC_MINE_35"].bus2.GetParent()
        if local == upstream:
            local = state.o["SW_PCC_MINE_35"].bus1.GetParent()
        channels += [(utility, "m:P:bus1", "pcc_p_mw"), (utility, "m:Q:bus1", "pcc_q_mvar"),
                     (upstream, "m:u", "pcc_grid_u_pu"), (local, "m:u", "pcc_local_u_pu"),
                     (upstream, "m:phiu", "pcc_grid_phase_deg"), (local, "m:phiu", "pcc_local_phase_deg")]
    if kind in ("motor_start", "motor_staged"):
        for label in ("MOTOR_I", "MOTOR_II"):
            channels += [(state.o[label], "s:speed", label + "_speed_pu"),
                         (state.o[label], "m:I:bus1", label + "_current_ka")]
    for tag, (conv, port, ctl, _) in units.items():
        channels += [(conv, "m:P:bus1", f"{tag}_p_mw"), (conv, "m:I:bus1", f"{tag}_current_ka"),
                     (port, "m:u", f"{tag}_u_pu"), (ctl, "s:f_hz", f"{tag}_frequency_hz"),
                     (ctl, "s:th", f"{tag}_angle_rad"), (ctl, "s:trip", f"{tag}_trip")]
        if kind == "grid_fault":
            for variable in ("u", "io_r", "io_i", "pp", "qq"):
                channels.append((ctl, "s:" + variable, f"{tag}_{variable}_dsl"))
    return channels


def summarize(rows, kind, close_at):
    monitored = PCS[1:] if kind == "s007" else PCS
    stop = close_at if close_at is not None else rows[-1]["time_s"]
    after = [r for r in rows if ON <= r["time_s"] < stop + 1e-8]
    if not after:
        raise ValueError("Empty post-event time range")
    f_fields = [m + "_frequency_hz" for m in monitored]
    voltages = [site + "_u_pu" for site in SITES]
    tail = [r for r in after if r["time_s"] >= stop - 0.5]
    freq = [r[field] for r in after for field in f_fields]
    local = [r[v] for r in after for v in voltages]
    rates = [abs(b[f] - a[f]) / (b["time_s"] - a["time_s"])
             for a, b in zip(after, after[1:]) if b["time_s"] - a["time_s"] > 0.00499
             for f in f_fields]
    result = {"frequency_min_hz": min(freq), "frequency_max_hz": max(freq),
              "max_frequency_abs_deviation_hz": max(abs(f - 50) for f in freq),
              "max_sampled_rocof_hz_per_s": max(rates, default=None),
              "all_station_voltage_min_pu": min(local),
              "tail_frequency_hz": [min(r[f] for r in tail for f in f_fields),
                                    max(r[f] for r in tail for f in f_fields)],
              "voltage_recovery_above_09_s": settling(after, ON, lambda r: all(r[v] >= 0.9 for v in voltages)),
              "frequency_recovery_band_05_s": settling(after, ON, lambda r: all(abs(r[f] - 50) <= 0.5 for f in f_fields)),
              "pcs_trips": {m: max(r[f"{m}_trip"] for r in rows) for m in PCS},
              "pcs_last_active_mw": {m: after[-1][f"{m}_p_mw"] for m in PCS},
              "last_time_s": rows[-1]["time_s"]}
    if kind in ("planned", "unplanned"):
        pre = [r for r in rows if 0.1 < r["time_s"] < 0.4]
        result["prefault_pcc_mw_mvar"] = [sum(r[k] for r in pre) / len(pre) for k in ("pcc_p_mw", "pcc_q_mvar")]
        result["island_pcc_last_mw"] = after[-1]["pcc_p_mw"]
        # Check the live utility side and the disconnected station side immediately before reclose.
        # The phase, voltage and frequency gates are a documented simulation assumption.
        def connection_gap(r):
            return {"phase_deg": (r["pcc_local_phase_deg"] - r["pcc_grid_phase_deg"] + 180) % 360 - 180,
                    "voltage_pu": r["pcc_local_u_pu"] - r["pcc_grid_u_pu"],
                    "frequency_hz": max(abs(r[k] - 50) for k in f_fields)}
        if close_at is None:
            ready = [r for r in after if r["time_s"] >= ON + 1.0
                     and abs(r["pcc_p_mw"]) < 0.01
                     and abs(connection_gap(r)["phase_deg"]) <= 10
                     and abs(connection_gap(r)["voltage_pu"]) <= 0.05
                     and connection_gap(r)["frequency_hz"] <= 0.1]
            if ready:
                t = ready[0]["time_s"]
                result["first_sync_candidate"] = {"time_s": t, **connection_gap(ready[0])}
        else:
            last_island = [r for r in rows if r["time_s"] < close_at][-1]
            result["pre_reclose_gap"] = connection_gap(last_island)
            result["reclose_tail_pcc_p_mw"] = rows[-1]["pcc_p_mw"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("kind", choices=("s007", "planned", "unplanned", "grid_fault", "motor_start", "motor_staged"))
    parser.add_argument("mode", choices=("A1", "B1"))
    parser.add_argument("--output", type=Path, default=HERE)
    parser.add_argument("--reclose-at", type=float)
    parser.add_argument("--p-ref-adjust-mw", type=float, default=0.0)
    parser.add_argument("--adjust-time", type=float, default=3.0)
    parser.add_argument("--fault-bus", choices=SITES, default="BUS_LOAD_10_II")
    parser.add_argument("--fault-time", type=float, default=0.66)
    parser.add_argument("--voltage-projection", action="store_true")
    parser.add_argument("--continuous-cap", action="store_true")
    parser.add_argument("--second-motor-at", type=float, default=4.0)
    parser.add_argument("--stop", type=float, default=8.0)
    parser.add_argument("--step", type=float, default=0.005)
    args = parser.parse_args()
    root, out = args.workspace.resolve(), args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    name = f"{args.kind}_{args.mode}" + ("_reclose" if args.reclose_at is not None else "")
    if args.p_ref_adjust_mw:
        name += '_resync'
    if args.kind == "grid_fault":
        name += f"_{args.fault_bus}_{args.fault_time:g}"
        if args.voltage_projection:
            name += "_projection"
        if args.continuous_cap:
            name += "_current_guard"
    prior_runner = load_module("d4_native", WEEK1 / "d4_cap_rule/run_native.py")
    record = {"kind": args.kind, "controller": args.mode, "native_commands": [],
              "integration": {"step_s": args.step, "stop_s": args.stop}}
    sys.stdout.reconfigure(errors="backslashreplace")
    try:
        with prior_runner.native_context(root / "outputs/tr4_t4_followup", args.runtime.resolve(), "pkg2") as (ctx, pf, _, sha):
            from controlled_state import ControlledState

            app = ctx.app
            state = ControlledState(ctx)
            record["source_pfd_sha256"] = sha
            record["workspace"] = app.GetWorkspaceDirectory()
            pq, caps, taps, operating = inputs(root, ctx, state, args.kind)
            record.update(operating_point=operating, capacitor_steps=caps)
            if args.kind in ("motor_start", "motor_staged"):
                starters = ("MOTOR_I",) if args.kind == "motor_start" else ("MOTOR_I", "MOTOR_II")
                prior = root / "outputs/tr4_week1/source/verified_route_v02"
                motor_archive = prior / "interlock/rms_20261210_180401_826203/exports/run.json"
                import json

                saved = json.loads(motor_archive.read_text(encoding="utf-8-sig"))
                effective = {**saved["native_type"], **saved["rms_equivalent"], **saved["effective_type"]}
                for motor_name in ("MOTOR_I", "MOTOR_II"):
                    item = state.o[motor_name]
                    for field in ("i_mode", "i_trans", "puSI", "i_cage", "frequ", "nppol", "ugn", "cosn",
                                  "effic", "anend", "rstr", "xstr", "xm", "rrtrA", "xrtrA", "aiazn",
                                  "coazn", "amkzn", "aslkp", "pgn", "tag"):
                        if field in effective:
                            item.typ_id.SetAttribute(field, effective[field]["value"])
                    item.mdmex = 2.0
                    if motor_name in starters:
                        state.o["SW_" + motor_name].on_off = 0
                unloaded = sum(float(state.o[label].pgini) for label in starters)
                pq = {name: (power - unloaded / len(PCS), reactive) for name, (power, reactive) in pq.items()}
                record["motor_start_model"] = {"load_torque_exponent": 2.0, "unloaded_prefault_mw_model_input": unloaded}
            block, units = prepare_sources(app, state, args.mode, args.kind, pq, caps, taps)
            if args.voltage_projection:
                assert args.kind == "grid_fault"
                lines = list(block.sAddEquat)
                for index, line in enumerate(lines):
                    if line == "e = e0 + mq*(q0-qq)":
                        lines[index] = "e = lim(e0 + mq*(q0-qq),0.85,1.15)"
                    if line == "id_ss = lim(id_req,-ImaxSS,ImaxSS)":
                        lines[index] = "IlimU = ImaxSS/max(1,u)\nid_ss = lim(id_req,-IlimU,IlimU)"
                    if line == "iq_cap = sqrt(max(0,sqr(ImaxSS)-sqr(id_ss)))":
                        lines[index] = "iq_cap = sqrt(max(1e-12,sqr(IlimU)-sqr(id_ss)))"
                block.sAddEquat = [part for text in lines for part in text.splitlines()]
                record["voltage_projection"] = {"internal_emf_min_max_pu": [0.85, 1.15],
                                                "steady_state_apparent_power_projection": True}
            if args.continuous_cap:
                assert args.kind == "grid_fault"
                curves = []
                for line in block.sAddEquat:
                    if line.startswith("u1r_in ="):
                        curves += ["blendU = lim((u-0.75)/0.15,0,1)",
                                   "guardI = (1-blendU)*ImaxF+blendU*ImaxSS/max(1,u)",
                                   "guardGain = min(1,guardI/sqrt(max(1e-12,sqr(io_r)+sqr(io_i))))"]
                        line = line.replace("io_i*(1-trip)", "io_i*guardGain*(1-trip)")
                    if line.startswith("u1i_in ="):
                        line = line.replace("io_r*(1-trip)", "io_r*guardGain*(1-trip)")
                    curves.append(line)
                block.sAddEquat = curves
                record["continuous_cap"] = {"transition_voltage_pu": [0.75, 0.9],
                                             "equations": curves[-5:]}
            log = record["native_commands"]
            execute(app, pf, "BlkDef.Check", block.Check, log)
            execute(app, pf, "ComLdf", state.ldf.Execute, log)
            assert app.IsLdfValid()
            if args.kind in ("planned", "unplanned"):
                near_target = operating["annual_pcc_q_mvar"]
                for _ in range(6):
                    mismatch = state.o[PCC].GetAttribute("m:Q:bus1") - near_target
                    if abs(mismatch) < 0.02:
                        break
                    for conv, _, _, _ in units.values():
                        cap = max(0.0, conv.sgn ** 2 - conv.pgini ** 2) ** 0.5
                        conv.qgini = max(-cap, min(cap, conv.qgini + mismatch / len(units)))
                    execute(app, pf, "ComLdf reactive balancing", state.ldf.Execute, log)
                record["pcc_initial_q_correction_error_mvar"] = state.o[PCC].GetAttribute("m:Q:bus1") - near_target
            def electrical_read(obj, attr):
                return obj.GetAttribute(attr) if obj.HasAttribute(attr) else None

            record["gfm_readback"] = {
                name: {
                    "port": port.loc_name, "port_u_pu": electrical_read(port, "m:u"),
                    "port_is_energized": port.IsEnergized(), "unit_terminal": conv.bus1.GetParent().loc_name,
                    "unit_outserv": conv.outserv, "unit_is_energized": conv.IsEnergized(),
                    "unit_p_mw": electrical_read(conv, "m:P:bus1"),
                    "switch_closed": join.on_off, "switch_outserv": join.outserv,
                    "original_bus": join.bus1.GetParent().loc_name,
                    "original_bus_is_energized": join.bus1.GetParent().IsEnergized(),
                    "original_bus_u_pu": electrical_read(join.bus1.GetParent(), "m:u"),
                }
                for name, (conv, port, _, join) in units.items()
            }
            record["parameters"] = initialize_group(units, args.mode)
            events = app.GetFromStudyCase("IntEvt")
            reset_events(events)
            if args.kind == "s007":
                switch(events, "Open_BESS_A_collector_breaker", state.o["SW_LINE_BESS_A"], ON, False)
                switch(events, "Open_local_PCS_A", units["BESS_A"][3], ON, False)
                record["reference_event"] = "SUP_OUT_LINE_BESS_A"
            elif args.kind == "grid_fault":
                fault(events, "Apply_terminal_short", state.o[args.fault_bus], ON, 0)
                fault(events, "Clear_terminal_short", state.o[args.fault_bus], ON + args.fault_time, 4)
                record["fault"] = {"bus": args.fault_bus, "on_s": ON, "off_s": ON + args.fault_time}
            elif args.kind in ("motor_start", "motor_staged"):
                switch(events, "Close_motor_I", state.o["SW_MOTOR_I"], ON, True)
                if args.kind == "motor_staged":
                    switch(events, "Close_motor_II", state.o["SW_MOTOR_II"], args.second_motor_at, True)
            else:
                pcc = state.o["SW_PCC_MINE_35"]
                switch(events, "Separate_mine_PCC", pcc, ON, False)
                if args.p_ref_adjust_mw:
                    assert args.kind == "unplanned" and args.adjust_time > ON
                    adjustment = {}
                    for label, (conv, _, controller, _) in units.items():
                        p0 = record["parameters"][label]["p0"]
                        updated = p0 + args.p_ref_adjust_mw / (len(units) * conv.sgn)
                        assert abs(updated) < 1.0
                        change = events.CreateObject("EvtParam", f"Raise_dispatch_{label}")
                        change.p_target, change.time = controller, args.adjust_time
                        change.variable, change.value = "p0", f"{updated:.12g}"
                        adjustment[label] = updated
                    record["resync_redispatch"] = {"time_s": args.adjust_time,
                                                    "total_mw": args.p_ref_adjust_mw,
                                                    "requested_p_ref_pu": adjustment}
                if args.reclose_at is not None:
                    switch(events, "Reclose_mine_PCC", pcc, args.reclose_at, True)
            channels = select_channels(state, units, args.kind)
            wave = run_rms(app, pf, name, events, channels, args.stop, log, step=args.step)
            write_csv(out / f"{name}.csv", wave)
            record["metrics"] = summarize(wave, args.kind, args.reclose_at)
            if args.kind == "grid_fault":
                clearing = record["fault"]["off_s"]
                survivor = min(min(row[s + "_u_pu"] for s in SITES) for row in wave if ON <= row["time_s"] < clearing)
                record["metrics"]["fault_station_minimum_pu"] = survivor
                record["metrics"]["maximum_station_voltage_pu"] = max(
                    row[site + "_u_pu"] for row in wave for site in SITES)
                record["metrics"]["maximum_pcs_current_pu"] = max(
                    row[tag + "_current_ka"] * 3 ** 0.5 * float(units[tag][1].uknom) / float(units[tag][0].sgn)
                    for row in wave for tag in PCS)
                record["metrics"]["tail_max_abs_pcs_active_pu"] = max(
                    abs(row[tag + "_p_mw"]) / float(units[tag][0].sgn)
                    for row in wave if row["time_s"] >= args.stop-0.5 for tag in PCS)
                record["metrics"]["frequency_after_clear_s"] = settling(
                    wave, clearing, lambda row: all(abs(row[f"{name}_frequency_hz"] - 50) <= 0.5 for name in PCS))
            if args.kind in ("motor_start", "motor_staged"):
                starting_times = {"MOTOR_I": ON}
                if args.kind == "motor_staged":
                    starting_times["MOTOR_II"] = args.second_motor_at
                record["motor_start"] = {
                    tag: {
                        "start_command_s": start,
                        "maximum_current_ka": max(row[tag + "_current_ka"] for row in wave),
                        "initial_speed_pu": wave[0][tag + "_speed_pu"],
                        "tail_min_speed_pu": min(row[tag + "_speed_pu"] for row in wave if row["time_s"] >= args.stop - 0.5),
                        "time_to_hold_090_speed_s": settling(wave, start, lambda row: row[tag + "_speed_pu"] >= 0.9),
                    }
                    for tag, start in starting_times.items()
                }
            print(name, record["metrics"], record.get("motor_start", ""), flush=True)
    except (AssertionError, AttributeError, KeyError, RuntimeError, StopIteration, TypeError, ValueError) as exc:
        record["error"] = repr(exc)
        raise
    finally:
        write_json(out / f"{name}.json", record)


if __name__ == "__main__":
    main()
