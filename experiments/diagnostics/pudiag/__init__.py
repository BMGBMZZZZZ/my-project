"""pudiag: a prototype of explainable diagnostics for pandapower networks.

``diagnose(net)`` checks the data, attempts the power flow and, where that
fails, looks for the reason. It returns a :class:`~pudiag.model.Report` that
renders as text (``report.to_text()``) or JSON (``report.to_json()``).

This is an experiment (see ``experiments/diagnostics/README.md``), not an API.
"""

from __future__ import annotations

import copy
from typing import Any

import numpy as np

from .checks import run_static_checks, shift_potentials
from .evidence import explain_failure, implausible_results
from .model import NETWORK, Diagnostic, Edit, Fix, Location, Report
from .network import (BuildFailure, as_runpp, kernel_problem, losses_mw, pandapower_outcome, plausible, settings, solve,
                      try_edits, uncovered)

__all__ = ["Diagnostic", "Edit", "Fix", "Location", "Report", "diagnose"]

#: Fixes tried on a copy of the network, at most.
MAX_VERIFICATIONS = 32
#: Findings of the solver that a confirmed data error accounts for.
SYMPTOMS = ("PU0401", "PU0403", "PU0404", "PU0501")
#: Findings about angles: their fixes leave convergence alone and show in the losses.
ANGLE_CODES = ("PU0301", "PU0302")
#: Findings after which the tables cannot be turned into a numeric problem.
UNUSABLE = ("PU0212", "PU0104")
#: A fix to an angle counts as confirmed if the losses fall below this share.
LOSS_RATIO = 0.8


def diagnose(net: Any, verify: bool = True, **runpp_options: Any) -> Report:
    """Diagnoses ``net`` without modifying it. ``runpp_options`` are the
    options the caller would pass to ``pandapower.runpp``."""
    report = Report()
    options = settings(runpp_options)
    for diagnostic in run_static_checks(copy.deepcopy(net), options):
        report.add(diagnostic)

    # What the caller sees, with the caller's own options and solver.
    real = pandapower_outcome(net, **runpp_options)
    report.power_flow = {"pandapower": "converges" if real.converged else real.error}
    if real.converged:
        seen = real.vm[net.bus.in_service.fillna(False).astype(bool)]
        finite = seen.dropna()
        report.power_flow["summary"] = (
            f"runpp converges, voltages {finite.min():.3f} to {finite.max():.3f} p.u."
            + (f"; {int(seen.isna().sum())} in-service buses without a result" if seen.isna().any() else "")
            if len(finite) else "runpp returns without a single bus voltage")
    else:
        report.power_flow["summary"] = f"runpp raises {real.error}"

    base_ok, base_losses, base_unsupplied = False, None, None
    if any(d.code in UNUSABLE for d in report.diagnostics):
        # Numbers that are not there cannot be solved around.
        return _finish(report)
    problem = kernel_problem(copy.deepcopy(net), **options)
    withheld = uncovered(net, options)
    if isinstance(problem, BuildFailure):
        if problem.kind == "Bypassed" and real.converged:
            return _finish(report)  # nothing to solve, and pandapower agrees
        if not real.converged and not report.errors():
            report.add(Diagnostic(
                "PU0400", "error", "pandapower cannot set up the power flow, and no data check explains why",
                Location(NETWORK), evidence=[real.error or f"{problem.kind}: {problem.message}"], confidence=0.3,
            ))
    else:
        base_unsupplied = problem.unsupplied
        direct = solve(problem, **as_runpp(options))
        agree = direct.converged == real.converged
        if agree and direct.converged:
            ours = np.array([abs(direct.v[problem.row_of_bus[b]]) for b in real.vm.index if b in problem.row_of_bus])
            theirs = np.array([real.vm.at[b] for b in real.vm.index if b in problem.row_of_bus])
            agree = bool(len(ours) == 0 or np.nanmax(np.abs(ours - theirs)) < 1e-3)
        if withheld or not agree:
            # The problem at the kernel's door is not the one runpp solves.
            reason = ("pandapower models " + ", ".join(withheld) + " inside its iteration" if withheld else
                      "the constant-power problem taken from pandapower does not reproduce what runpp does")
            report.add(Diagnostic(
                "PU0405", "error" if not real.converged else "note",
                "runpp fails, and the cause is outside what this analysis can see" if not real.converged
                else "evidence from the solver is withheld for this network",
                Location(NETWORK),
                evidence=[reason, "findings of the solver (PU0401 to PU0404, PU0501) and the trial of fixes rest on that "
                                  "problem and are left out rather than reported wrongly"]
                + ([real.error] if real.error else []),
                confidence=0.3,
            ))
            return _finish(report)
        if direct.converged:
            base_ok = plausible(problem, direct)
            base_losses = losses_mw(problem, direct.v)
            report.power_flow.update(converged=True, iterations=direct.iterations, losses_mw=base_losses)
            for diagnostic in implausible_results(net, problem, direct.v):
                report.add(diagnostic)
        else:
            patient = solve(problem, tolerance_pu=float(options["tolerance_mva"]), max_iterations=60)
            found, facts = explain_failure(net, problem, options, patient.iterations if patient.converged else None)
            for diagnostic in found:
                report.add(diagnostic)
            report.power_flow.update(converged=False, **facts)
            if options.get("init") == "flat":
                _flat_start(net, report, options)

    if verify:
        _verify(net, report, base_ok, base_losses, base_unsupplied, options)
    return _finish(report)


def _finish(report: Report) -> Report:
    _settle(report)
    return report


def _flat_start(net: Any, report: Report, options: dict[str, Any]) -> None:
    potential, _, _, _ = shift_potentials(net)
    spread = max((abs(a) for a in potential.values()), default=0.0)
    if spread < 30.0:
        return
    retry = kernel_problem(copy.deepcopy(net), **{**options, "init": "dc"})
    helped = not isinstance(retry, BuildFailure) and plausible(retry, solve(retry, **as_runpp(options)))
    report.add(Diagnostic(
        "PU0303", "error", f"the flat start is up to {spread:.0f} degrees away from where the transformers put the voltages",
        Location("trafo", None, "shift_degree"),
        evidence=["transformer vector groups shift whole parts of the network; a start at zero degrees everywhere "
                  "is not near any solution, and Newton does not find one from there"],
        cause='init="flat" on a network with phase-shifting transformers',
        fixes=[Fix('run with init="dc" (pandapower\'s default for this algorithm)', [], verified=helped,
                   effect="the power flow converges" if helped else None)],
        confidence=0.95 if helped else 0.5,
    ))


def _verify(net: Any, report: Report, base_ok: bool, base_losses: float | None, base_unsupplied: int | None,
            options: dict[str, Any]) -> None:
    """Tries proposed fixes on copies of the network, with the caller's own
    solver settings. A fix counts as verified if the power flow, which failed
    or gave implausible voltages before, converges to plausible voltages with
    it and leaves no more buses without supply than before. That shows the fix
    removes the symptom; it does not show that the value is right."""
    # One trial for every finding before any finding gets a second.
    queue = []
    ordered = report.sorted()
    for position in range(max((len(d.fixes) for d in ordered), default=0)):
        queue += [(d, d.fixes[position]) for d in ordered if position < len(d.fixes)]
    budget = MAX_VERIFICATIONS
    for diagnostic, fix in queue:
        if not fix.edits or fix.verified is not None:
            continue
        if budget == 0:
            fix.effect = f"not tried: the limit of {MAX_VERIFICATIONS} trials per diagnosis was reached"
            report.power_flow["fixes_not_tried"] = report.power_flow.get("fixes_not_tried", 0) + 1
            continue
        budget -= 1
        if diagnostic.code == "PU0102":
            # pandapower converges without the section; the test is whether it is back.
            trial = try_edits(net, fix.edits, options, must_supply=diagnostic.location.index)
            fix.verified, fix.effect = trial.ok, trial.effect
            continue
        trial = try_edits(net, fix.edits, options, at_most_unsupplied=base_unsupplied)
        fix.unsupplied = trial.unsupplied
        if base_ok:
            # Convergence after the change proves nothing here. A wrong
            # vector group in a loop shows as circulating power instead.
            if not trial.ok:
                fix.verified, fix.effect = False, "with this change: " + trial.effect
            elif (diagnostic.code in ANGLE_CODES and base_losses and trial.losses_mw is not None
                    and trial.losses_mw < LOSS_RATIO * base_losses):
                fix.verified = True
                fix.effect = f"network losses fall from {base_losses:.4g} MW to {trial.losses_mw:.4g} MW"
                diagnostic.confidence = min(1.0, diagnostic.confidence + 0.1)
            elif diagnostic.code in ANGLE_CODES and base_losses and trial.losses_mw is not None:
                fix.effect = f"converges either way; network losses {base_losses:.4g} MW before, {trial.losses_mw:.4g} MW after"
            else:
                fix.effect = "the power flow converges with and without this change"
            continue
        fix.verified, fix.effect = trial.ok, trial.effect

    # Without a reference nothing is supplied before; of the ways to bring
    # one back, only those that leave the fewest buses dark count.
    for diagnostic in report.diagnostics:
        if diagnostic.code == "PU0101":
            dark = [getattr(fix, "unsupplied", None) for fix in diagnostic.fixes if fix.verified]
            best = min((d for d in dark if d is not None), default=None)
            for fix in diagnostic.fixes:
                left = getattr(fix, "unsupplied", None)
                if fix.verified and best is not None and left is not None and left > best:
                    fix.verified = False
                    fix.effect = f"{fix.effect}; but {left} buses are left without supply"
    for diagnostic in report.diagnostics:
        if not base_ok and any(fix.verified for fix in diagnostic.fixes):
            diagnostic.confidence = min(1.0, diagnostic.confidence + 0.3)
            if diagnostic.severity != "error" and diagnostic.code not in SYMPTOMS:
                # What decides between failing and solving is not a side remark.
                diagnostic.severity = "error"


def _settle(report: Report) -> None:
    """One cause, one finding: a culprit found by removal that a data check had
    already named is folded into that check, consequences of a structural
    error are dropped, two rules at one cell become one finding, and what the
    solver saw becomes a note once a finding with a confirmed fix, or an
    element whose removal lets the power flow converge, accounts for it."""
    by_place = {(d.location.table, d.location.index): d for d in report.diagnostics if d.code in ("PU0240", "PU0241")}
    swapped = {d.location.index for d in report.diagnostics if d.code == "PU0208"}
    # Pairs of buses fused across voltage levels: a loop through them cannot close.
    fused = [{place.index for place in d.related if place.table == "bus"} for d in report.diagnostics if d.code == "PU0103"]
    too_long = {d.location.index for d in report.diagnostics if d.code == "PU0203"}
    kept = []
    for diagnostic in report.diagnostics:
        twin = by_place.get((diagnostic.location.table, diagnostic.location.index))
        trafos = {place.index for place in [diagnostic.location, *diagnostic.related] if place.table == "trafo"}
        if diagnostic.code == "PU0402" and twin is not None:
            twin.evidence.extend(diagnostic.evidence[:1])
            twin.confidence = min(1.0, twin.confidence + 0.2)
            twin.severity = "error"
            twin.confirmed_by_removal = True
        elif diagnostic.code in ("PU0301", "PU0304") and swapped & trafos:
            continue
        elif diagnostic.code == "PU0301" and any(pair <= set(getattr(diagnostic, "loop_buses", ())) for pair in fused if pair):
            continue
        elif diagnostic.code == "PU0211" and diagnostic.location.index in too_long:
            continue  # a line a thousand times too long charges a thousand times too much
        else:
            kept.append(diagnostic)
    report.diagnostics = kept

    # Two rules that point at the same cell are one finding.
    merged: list[Diagnostic] = []
    first_at: dict[tuple[str, int | None, str | None], Diagnostic] = {}
    for diagnostic in report.sorted():
        place = (diagnostic.location.table, diagnostic.location.index, diagnostic.location.column)
        first = first_at.get(place)
        if first is None or diagnostic.location.table == NETWORK or diagnostic.code in SYMPTOMS or first.code in SYMPTOMS:
            first_at.setdefault(place, diagnostic)
            merged.append(diagnostic)
            continue
        first.evidence.append(f"also {diagnostic.code}: {diagnostic.title}")
        known = {tuple(str(edit) for edit in fix.edits) for fix in first.fixes}
        first.fixes.extend(fix for fix in diagnostic.fixes if tuple(str(edit) for edit in fix.edits) not in known)
    report.diagnostics = merged

    # Many notes of one kind are one note.
    alike: dict[tuple[str, str, str | None], list[Diagnostic]] = {}
    for diagnostic in report.diagnostics:
        if diagnostic.severity == "note" and diagnostic.location.index is not None:
            alike.setdefault((diagnostic.code, diagnostic.location.table, diagnostic.location.column), []).append(diagnostic)
    for (code, table, column), members in alike.items():
        if len(members) > 3:
            dropped = {id(member) for member in members}
            report.diagnostics = [d for d in report.diagnostics if id(d) not in dropped]
            report.add(Diagnostic(
                code, "note", f"{len(members)} rows: {members[0].title}", Location(table, None, column),
                related=[member.location for member in members[:5]], evidence=list(members[0].evidence),
                confidence=members[0].confidence,
            ))

    causes = [d for d in report.sorted() if d.code not in SYMPTOMS and d.code != "PU0102" and d.severity == "error"
              and (d.code == "PU0402" or getattr(d, "confirmed_by_removal", False) or any(f.verified for f in d.fixes))]
    if not causes:
        return
    cause = causes[0]
    for diagnostic in report.diagnostics:
        if diagnostic.code in SYMPTOMS:
            diagnostic.severity = "note"
            diagnostic.fixes = []
            diagnostic.evidence.append(f"accounted for by {cause.code} at {cause.location}")
