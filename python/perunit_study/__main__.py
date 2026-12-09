"""``python -m perunit_study e1|e2|e3|e4|sc-factor|e5|e6-droop|e6-margin|r|cross-check|pf-handover|pf-selfcheck|pf-compare``: run a stage and write its outputs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config as config_module
from . import crosscheck, e1, e2, e3, e4, e6, reuse, sc_factor, sensitivity
from .inputs import TOPOLOGIES
from .kernel import BACKENDS
from .pf import cli as pf_cli


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m perunit_study", description=__doc__)
    parser.add_argument("--config", type=Path, default=None, help="configuration file (default: the packaged criteria.json)")
    sub = parser.add_subparsers(dest="stage", required=True)
    p1 = sub.add_parser("e1", help="recompute the published TR4 sections and compare with pandapower")
    p1.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository, unpacked")
    p1.add_argument("--out", type=Path, required=True, help="report file (JSON)")
    p2 = sub.add_parser("e2", help="survival matrices of the four topologies")
    p2.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
    p2.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
    p2.add_argument("--out", type=Path, required=True, help="output directory")
    p2.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
    p2.add_argument("--only-sections", nargs="+", default=None, help="section IDs, for a partial run")
    p2.add_argument("--processes", type=int, default=1)
    p3 = sub.add_parser("e3", help="survival matrices with controls, and the Ik max scan")
    for p in (p3,):
        p.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
        p.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
        p.add_argument("--out", type=Path, required=True, help="output directory")
        p.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
        p.add_argument("--only-sections", nargs="+", default=None, help="section IDs, for a partial run")
        p.add_argument("--processes", type=int, default=1)
        p.add_argument("--full", action="store_true", help="solve every cell on its own: no case solved once for the scenarios that share it (same files, for a check)")
    p4 = sub.add_parser("e4", help="minimum mode cover, ranking, criteria table, motor starting")
    p4.add_argument("--e3", type=Path, required=True, help="output directory of the e3 stage")
    p4.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
    p4.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
    p4.add_argument("--out", type=Path, required=True, help="output directory")
    p4.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
    p5 = sub.add_parser("sc-factor", help="sensitivity: the ranking against the converter contribution to Ik max")
    p5.add_argument("--e3", type=Path, required=True, help="output directory of the e3 stage, cells.csv included")
    p5.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
    p5.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
    p5.add_argument("--out", type=Path, required=True, help="output directory")
    p5.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
    later = {
        "e5": sub.add_parser("e5", help="sensitivity: ranking and minimum cover against each assumption, one at a time"),
        "e6-droop": sub.add_parser("e6-droop", help="droop power flow off grid: frequency deviation and shares, against the balancing source of E3"),
        "e6-margin": sub.add_parser("e6-margin", help="static voltage stability margin of the best topology in the modes of its cover"),
    }
    for p in later.values():
        p.add_argument("--e3", type=Path, required=True, help="output directory of the e3 stage, cells.csv included")
        p.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
        p.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
        p.add_argument("--out", type=Path, required=True, help="output directory")
        p.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
        p.add_argument("--only-sections", nargs="+", default=None, help="section IDs, for a partial run (those of the e3 run)")
        p.add_argument("--processes", type=int, default=1)
    cross = sub.add_parser("cross-check", help="the E3 matrices solved again by another program (pandapower), held against the E3 run")
    cross.add_argument("--e3", type=Path, required=True, help="output directory of the e3 stage, cells.csv included")
    cross.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
    cross.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
    cross.add_argument("--out", type=Path, required=True, help="output directory")
    cross.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
    cross.add_argument("--only-sections", nargs="+", default=None, help="section IDs, for a partial run (those of the e3 run)")
    cross.add_argument("--processes", type=int, default=1)
    cross.add_argument("--backend", default="pandapower", choices=[b for b in BACKENDS if b != "perunit"])
    cross.add_argument("--full", action="store_true", help="solve every cell on its own")
    later["e5"].add_argument("--work", type=Path, required=True, help="directory for the matrices of the variants (large, not kept with the results)")
    later["e5"].add_argument("--only", nargs="+", default=None, help="names of cases of sensitivity.cases")
    for name in later:
        later[name].add_argument("--full", action="store_true", help="solve every cell on its own: no case solved once for several scenarios, no part taken from the E3 run (same results, for a check)")
    later["e6-droop"].add_argument("--also-percent", type=float, nargs="+", default=[], help="other common droops, in percent: their summaries are made from this solve, not solved")
    later["e6-droop"].add_argument("--work", type=Path, default=None, help="directory for the matrices with the island modes as the droop power flow has them")
    later["e6-droop"].add_argument("--percent", type=float, default=None, help="a common droop in percent in place of droop.droop_percent.default")
    pr = sub.add_parser("r", help="reuse of the stored results: envelope, attribution and levers, protection pre-screen, mode transitions, annual losses")
    pr.add_argument("--e3", type=Path, required=True, help="output directory of the e3 stage, cells.csv included")
    pr.add_argument("--e4", type=Path, required=True, help="output directory of the e4 stage")
    pr.add_argument("--e5", type=Path, default=None, help="output directory of the e5 stage (for the levers of R2)")
    pr.add_argument("--e5-work", type=Path, default=None, help="the --work directory of that e5 run, with the matrices of the variants")
    pr.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
    pr.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
    pr.add_argument("--out", type=Path, required=True, help="output directory")
    pr.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
    pf_cli.add_parsers(sub)
    args = parser.parse_args(argv)
    cfg = config_module.load(args.config)

    if args.stage.startswith("pf-"):
        return pf_cli.run(args, cfg)

    if args.stage == "r":
        summary = reuse.run(args.e3, args.e4, args.e5, args.e5_work, args.cases, args.sections, args.out, config=cfg, topologies=args.topologies)
        for t in args.topologies:
            first = summary["r2"]["attribution"][t]["top"][0]
            years = ", ".join(f"{g} {v['loss_mwh']:.0f} MWh" for g, v in summary["r5"][t]["by_group"].items())
            print(f"{t}: first cause {first['criterion']} / {first['device']} ({first['cells']} cells); overcurrent not viable for "
                  f"{summary['r3'][t]['并网']['objects_not_viable']} objects on grid, {summary['r3'][t]['离网']['objects_not_viable']} off grid; losses {years}")
        print(f"{summary['r4']['topology']}: {summary['r4']['pairs_without_a_legal_path']} of {summary['r4']['pairs']} pairs of modes without a legal switching path")
        return 0

    if args.stage == "cross-check":
        summary = crosscheck.run(args.e3, args.cases, args.sections, args.out, config=cfg, topologies=args.topologies, sections=args.only_sections, processes=args.processes, backend=args.backend, full=args.full)
        print(f"{summary['backend']}: {summary['cells']} cells, {summary['cells_with_another_verdict']} with another verdict, {summary['cells_with_another_binding_criterion']} with another binding criterion, "
              f"{summary['cells_with_other_capacitors_or_taps']} with other capacitors or taps; matrices the same files: {summary['matrices_are_the_same_files']}")
        return 0

    if args.stage == "e5":
        summary = sensitivity.run(args.e3, args.cases, args.sections, args.out, args.work, config=cfg, topologies=args.topologies, sections=args.only_sections, processes=args.processes, only=args.only, full=args.full)
        for name, case in summary["cases"].items():
            print(f"{name} (assumption {case['assumption']}, {case['method']}): {case['verdict'] or 'recorded'}")
        return 0

    if args.stage == "e6-droop":
        summary = e6.run_droop(args.e3, args.cases, args.sections, args.out, config=cfg, topologies=args.topologies, sections=args.only_sections, processes=args.processes, percent=args.percent, work=args.work, also_percent=args.also_percent, full=args.full)
        found = summary["all"]
        print(f"droop {summary['droop_percent']['default']:g} %: {found['cells_with_islands_sharing']} cells with islands sharing, largest |df| {found['largest_abs_df_hz']} Hz at {found['largest_abs_df_at']}, "
              f"{found['cells_flagged']} flagged, {found['cells_whose_verdict_differs']} verdicts differ from the balancing source")
        return 0

    if args.stage == "e6-margin":
        summary = e6.run_margin(args.e3, args.cases, args.sections, args.out, config=cfg, topologies=args.topologies, sections=args.only_sections, processes=args.processes, full=args.full)
        print(f"{summary['topology']} {', '.join(summary['modes'])}: {summary['cells_with_a_margin']} cells with a margin, {summary['cells_at_the_cap']} at the cap, lowest {summary['lowest_margin_percent']} %")
        return 0

    if args.stage == "sc-factor":
        summary = sc_factor.run(args.e3, args.cases, args.sections, args.out, config=cfg, topologies=args.topologies)
        for name, item in summary["by_factor"].items():
            sets = ", ".join(f"{t} {s['mode_count']} modes, {s['scenarios_covered']} covered" for t, s in item["topologies"].items())
            print(f"factor {item['factor']:g}: {item['order_and_levels']} ({sets})")
        return 0

    if args.stage == "e1":
        report = {**e1.recompute(args.cases, cfg), **e1.manifest(args.cases, config_module.snapshot(cfg))}
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        for name, n in report["networks"].items():
            print(f"{name}: {n['sections_compared']} sections, max |dVm| {n['max_abs_dvm_pu']:.3e} p.u., max |dVa| {n['max_abs_dva_degree']:.3e} deg, vs published {n['max_abs_dvm_pu_vs_published']:.3e} p.u.")
        if report["refused"]:
            print("perunit refused:", file=sys.stderr)
            for message in sorted({r["message"] for r in report["refused"]}):
                print("  " + message, file=sys.stderr)
        return 0 if report["passed"] else 1

    if args.stage == "e4":
        summary = e4.run(args.e3, args.cases, args.sections, args.out, config=cfg, topologies=args.topologies)
        for row in summary["ranking"]:
            t = summary["topologies"][row["topology"]]
            print(f"{row['rank']}. {row['topology']}: bus-fault coverage {100 * row['coverage_bus_fault']:.1f}%, other {100 * row['coverage_other']:.1f}%, "
                  f"{row['mode_count']} modes ({', '.join(m['mode'] for m in t['modes'])}), {row['switch_count']} switches, exposure {row['weighted_exposure_h']:.0f} h")
        return 0

    if args.stage == "e3":
        summary = e3.run(args.cases, args.sections, args.out, config=cfg, topologies=args.topologies, sections=args.only_sections, processes=args.processes, full=args.full)
        for name, s in summary["topologies"].items():
            effect = s["control_effect"]
            print(f"{name}: {s['cells']} cells, {s['cells_passed']} pass; scenarios covered {effect['scenarios_covered_baseline']} without controls, "
                  f"{effect['scenarios_covered_with_controls_without_added_criteria']} with controls, {effect['scenarios_covered_with_controls']} with short circuit, peak current, capacitor step and power factor; "
                  f"Ik max cases failing {s['short_circuit_scan']['failing']} of {s['short_circuit_scan']['cases']}")
        return 0

    summary = e2.run(args.cases, args.sections, args.out, config=cfg, topologies=args.topologies, sections=args.only_sections, processes=args.processes)
    for name, s in summary["topologies"].items():
        print(f"{name}: {s['scenarios']} scenarios x {s['modes']} modes, {s['cells']} cells, {s['cells_passed']} pass ({100 * s['cell_pass_rate']:.1f}%), {s['scenarios_covered']} scenarios covered, grounding fails {s['cells_failing_grounding']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
