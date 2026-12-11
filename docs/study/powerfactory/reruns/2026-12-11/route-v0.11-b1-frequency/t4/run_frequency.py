"""Native T4 comparison on the archived study topology with one B1 parameter changed."""

import argparse
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
PRIOR = HERE.parents[1] / "route-v0.11-fault-closure"
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(PRIOR / "t4"))
import run_t4_fault as repair
import native_support as support
from tuning import apply_b1_droop


def name_number(value):
    return f"{value:g}".replace(".", "p")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("mode", choices=("A1", "B1"))
    parser.add_argument("--mp", type=float, default=0.04)
    parser.add_argument("--kind", choices=("unplanned", "grid_fault", "s007"), default="unplanned")
    parser.add_argument("--fault-time", type=float, choices=(0.26, 0.66), default=0.66)
    parser.add_argument("--step", type=float, default=0.005)
    parser.add_argument("--power-balance", action="store_true")
    args = parser.parse_args()
    if args.mode == "A1" and args.mp != 0.04:
        parser.error("The A1 comparison keeps the original droop.")

    study = repair.study
    apply_b1_droop(support, args.mp)
    audit = {"requested_b1_mp": args.mp if args.mode == "B1" else None,
             "shared_t4_fault_repair": "Continuous radial limit with 1.15 p.u. final voltage-command cap"}

    def create_block(app):
        block = repair.ORIGINAL_BLOCK(app)
        block.sAddEquat = repair.converter_equations(block, "command_cap")
        return block

    def prepare_sources(app, state, mode, kind, pq, caps, taps):
        return repair.prepare_sources(app, state, mode, kind, pq, caps, taps,
                                      audit.setdefault("source_ratings", {}))

    def channels(state, units, kind):
        values = repair.monitor_channels(state, units, kind)
        if kind != "grid_fault":
            for name, (conv, _, control, _) in units.items():
                values.extend([(conv, "m:Q:bus1", f"{name}_q_mvar"),
                               (control, "s:u1r_in", f"{name}_u1r_in_dsl"),
                               (control, "s:u1i_in", f"{name}_u1i_in_dsl"),
                               (control, "s:pp", f"{name}_pp_dsl")])
        if args.power_balance:
            measured = audit.setdefault("power_balance_channels", {})
            for category in ("load", "motor", "static_generator", "synchronous_machine", "external_grid"):
                for key in state.rows[category]:
                    obj = state.o[key]
                    if obj.outserv or not obj.IsEnergized():
                        continue
                    label = f"balance_{category}_{key}_p_mw"
                    values.append((obj, "m:P:bus1", label))
                    measured[label] = {"category": category, "name": key, "class": obj.GetClassName()}
        return values

    def run(app, pf, name, events, result_channels, stop, commands, **options):
        try:
            return repair.ORIGINAL_RUN(app, pf, name, events, result_channels, stop, commands, **options)
        finally:
            warn = app.GetOutputWindow().GetContent(pf.OutputWindow.MessageType.Warn) or []
            nonconverged = [line for line in warn if "不收敛" in line or "not converg" in line.lower()]
            audit["nonconvergence_count"] = len(nonconverged)
            if nonconverged:
                audit["nonconvergence_first_last"] = [nonconverged[0], nonconverged[-1]]

    def save(path, result):
        result["frequency_study"] = audit
        return repair.ORIGINAL_SAVE(path, result)

    study.create_block, study.prepare_sources, study.select_channels = create_block, prepare_sources, channels
    study.run_rms, study.write_json = run, save
    output = HERE / f"mp{name_number(args.mp)}_step{name_number(args.step)}"
    sys.argv[1:] = [str(args.workspace), str(args.runtime), args.kind, args.mode,
                    "--output", str(output), "--step", str(args.step), "--fault-time", str(args.fault_time)]
    study.main()


if __name__ == "__main__":
    main()
