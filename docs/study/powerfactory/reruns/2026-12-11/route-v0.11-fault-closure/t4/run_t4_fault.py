"""Re-run the original T4 fault with bounded, continuous converter current laws."""

import argparse
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
BASELINE = HERE.parents[1] / "route-v0.11-followup"
sys.path.insert(0, str(BASELINE / "system_rms"))
import run_t4 as study

ORIGINAL_BLOCK = study.create_block
ORIGINAL_CHANNELS = study.select_channels
ORIGINAL_PREPARE = study.prepare_sources
ORIGINAL_RUN = study.run_rms
ORIGINAL_SAVE = study.write_json


def converter_equations(block, law):
    lines = list(block.sAddEquat)
    if law == "original":
        return lines
    begin = lines.index("id_ss = lim(id_req,-ImaxSS,ImaxSS)")
    end = lines.index("io_i = select(u<0.85,scale*ii,s*id_ss+c*iq_ss)") + 1
    blend = [
        "wl = lim((u-0.80)/0.15,0,1)",
        "ws = sqr(wl)*(3-2*wl)",
        "icap = (1-ws)*ImaxF+ws*ImaxSS/max(1,u)",
        "iabs = sqrt(1e-12+sqr(ir)+sqr(ii))",
        "smoothden = 0.5*(iabs+icap+sqrt(sqr(iabs-icap)+1e-6))",
        "scale = icap/smoothden",
    ]
    if law in ("radial", "command_cap", "release", "dynamic_release"):
        limiter = ["io_r = scale*ir", "io_i = scale*ii"]
    else:
        limiter = [
            "iq_ss = lim(iq_req,-icap,icap)",
            "idcap = sqrt(max(1e-12,sqr(icap)-sqr(iq_ss)))",
            "id_ss = lim(id_req,-idcap,idcap)",
            "qweight = lim((u-0.80)/0.20,0,1)",
            "io_r = (1-qweight)*scale*ir+qweight*(c*id_ss-s*iq_ss)",
            "io_i = (1-qweight)*scale*ii+qweight*(s*id_ss+c*iq_ss)",
        ]
    lines[begin:end] = [*blend, *limiter]
    emf = lines.index("e = e0 + mq*(q0-qq)")
    lines[emf] = "e = lim(e0 + mq*(q0-qq),0.85,1.15)"
    if law in ("command_cap", "release", "dynamic_release"):
        output = lines.index("u1r_in = ur-xl*io_i*(1-trip)")
        assert lines[output + 1] == "u1i_in = ui+xl*io_r*(1-trip)"
        correction = ["cmdr = ur-xl*io_i", "cmdi = ui+xl*io_r"]
        if law in ("release", "dynamic_release"):
            correction += ["wr = lim((u-0.65)/0.30,0,1)", "rblend = sqr(wr)*(3-2*wr)"]
            if law == "dynamic_release":
                correction += ["er_target = e*cos(th)", "ei_target = e*sin(th)",
                               "inc(er_f) = e0*cos(th0)", "inc(ei_f) = e0*sin(th0)",
                               "er_f. = (er_target-er_f)/0.015", "ei_f. = (ei_target-ei_f)/0.015"]
                er, ei = "er_f", "ei_f"
            else:
                er, ei = "e*cos(th)", "e*sin(th)"
            correction += [f"cmdro = (1-rblend)*cmdr+rblend*{er}",
                           f"cmdio = (1-rblend)*cmdi+rblend*{ei}"]
        else:
            correction += ["cmdro = cmdr", "cmdio = cmdi"]
        lines[output:output + 2] = [*correction,
            "modgain = min(1,1.15/sqrt(max(1e-12,sqr(cmdro)+sqr(cmdio))))",
            "u1r_in = select(trip>0.5,ur,modgain*cmdro)",
            "u1i_in = select(trip>0.5,ui,modgain*cmdio)",
        ]
    return lines


def monitor_channels(state, units, kind):
    channels = ORIGINAL_CHANNELS(state, units, kind)
    if kind != "grid_fault":
        return channels
    for tag, (conv, port, ctl, _) in units.items():
        channels.extend([(conv, "m:Q:bus1", f"{tag}_q_mvar"), (port, "m:phiu", f"{tag}_port_angle_deg")])
        for name in ("ur", "ui", "e", "u1r_in", "u1i_in", "id_req", "iq_req"):
            channels.append((ctl, f"s:{name}", f"{tag}_{name}_dsl"))
    return channels


def prepare_sources(app, state, mode, kind, pq, caps, taps, ratings):
    block, units = ORIGINAL_PREPARE(app, state, mode, kind, pq, caps, taps)
    # Limits belong to the delivered PCS, rather than the demonstration template.
    for label, (converter, _, _, _) in units.items():
        source = state.o[label]
        changes = {}
        for field in ("cosn", "pmaxratf", "Pmax_uc", "Pmin_uc", "P_max"):
            if not source.HasAttribute(field) or not converter.HasAttribute(field):
                continue
            change = {"template": converter.GetAttribute(field), "source": source.GetAttribute(field)}
            try:
                change["return_code"] = converter.SetAttribute(field, change["source"])
                change["applied"] = converter.GetAttribute(field)
            except (AttributeError, RuntimeError, TypeError) as exc:
                change["error"] = repr(exc)
            changes[field] = change
        ratings[label] = changes
    return block, units


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("mode", choices=("A1", "B1"))
    parser.add_argument("--law", required=True,
                        choices=("original", "radial", "q_priority", "command_cap", "release", "dynamic_release"))
    parser.add_argument("--fault-time", type=float, default=0.66)
    parser.add_argument("--step", type=float, default=0.005)
    parser.add_argument("--tag", default="")
    parser.add_argument("--coupled-solve", action="store_true")
    parser.add_argument("--copy-source-ratings", action="store_true")
    args = parser.parse_args()

    def create_block(app):
        block = ORIGINAL_BLOCK(app)
        if args.law == "dynamic_release":
            block.sStates = [block.sStates[0] + ",er_f,ei_f"]
        block.sAddEquat = converter_equations(block, args.law)
        return block

    audit = {"law": args.law, "coupled_solve": args.coupled_solve}

    def run(app, pf, name, events, channels, stop, log, **options):
        inc = app.GetFromStudyCase("ComInc")
        settings = ("iopt_fastchk", "iopt_fastsol", "iopt_fastcon", "iopt_solvinc", "itrlx", "itrmx", "itrmxint")
        audit["solver_before"] = {key: inc.GetAttribute(key) for key in settings if inc.HasAttribute(key)}
        if args.coupled_solve:
            for attr in ("iopt_fastchk", "iopt_fastsol", "iopt_fastcon"):
                if inc.HasAttribute(attr):
                    inc.SetAttribute(attr, 0)
            for attr in ("itrlx", "itrmx", "itrmxint"):
                if inc.HasAttribute(attr):
                    inc.SetAttribute(attr, max(40, inc.GetAttribute(attr)))
        audit["solver_applied"] = {key: inc.GetAttribute(key) for key in audit["solver_before"]}
        try:
            return ORIGINAL_RUN(app, pf, name, events, channels, stop, log, **options)
        finally:
            warnings = app.GetOutputWindow().GetContent(pf.OutputWindow.MessageType.Warn) or []
            messages = [line for line in warnings if "不收敛" in line or "not converg" in line.lower()]
            audit["nonconvergence_count"] = len(messages)
            audit["nonconvergence_first_last"] = messages[:1] + messages[-1:] if messages else []

    def save(path, result):
        result["converter_and_solver"] = audit
        return ORIGINAL_SAVE(path, result)

    study.create_block = create_block
    study.run_rms = run
    study.write_json = save
    if args.copy_source_ratings:
        ratings = audit.setdefault("source_rating_readback", {})

        def prepare(app, state, mode, kind, pq, caps, taps):
            return prepare_sources(app, state, mode, kind, pq, caps, taps, ratings)

        study.prepare_sources = prepare
    study.select_channels = monitor_channels
    folder = HERE / f"{args.law}{args.tag}"
    sys.argv[1:] = [str(args.workspace), str(args.runtime), "grid_fault", args.mode,
                    "--output", str(folder), "--fault-time", str(args.fault_time), "--step", str(args.step)]
    study.main()


if __name__ == "__main__":
    main()
