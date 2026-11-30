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
from .model import Diagnostic, Edit, Fix, Location, Report
from .network import RUNPP_DEFAULTS, BuildFailure, kernel_problem, losses_mw, plausible, solve, try_edits

__all__ = ["Diagnostic", "Edit", "Fix", "Location", "Report", "diagnose"]

#: Fixes tried on a copy of the network, at most.
MAX_VERIFICATIONS = 16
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
    options the user would pass to ``pandapower.runpp``."""
    report = Report()
    options = {**RUNPP_DEFAULTS, **runpp_options}
    for diagnostic in run_static_checks(copy.deepcopy(net)):
        report.add(diagnostic)

    base_ok, base_losses = False, None
    if any(d.code in UNUSABLE for d in report.diagnostics):
        # Numbers that are not there cannot be solved around.
        report.power_flow = {"built": False, "summary": "not attempted: values are missing"}
        return report
    problem = kernel_problem(copy.deepcopy(net), **runpp_options)
    if isinstance(problem, BuildFailure):
        report.power_flow = {"built": False, "summary": f"pandapower stops before solving ({problem.kind}: {problem.message})"}
        if not report.errors():
            report.add(Diagnostic(
                "PU0400", "error", "pandapower cannot set up the power flow, and no data check explains why",
                Location("bus"), evidence=[f"{problem.kind}: {problem.message}"], confidence=0.3,
            ))
    else:
        direct = solve(problem, tolerance_pu=options["tolerance_mva"], max_iterations=int(options["max_iteration"]))
        if direct.converged:
            base_ok = plausible(problem, direct)
            base_losses = losses_mw(problem, direct.v)
            vm = np.abs(direct.v)
            report.power_flow = {"built": True, "converged": True, "iterations": direct.iterations,
                                 "losses_mw": base_losses,
                                 "summary": f"converges in {direct.iterations} steps, voltages {vm.min():.3f} to {vm.max():.3f} p.u."}
            for diagnostic in implausible_results(net, problem, direct.v):
                report.add(diagnostic)
        else:
            found, facts = explain_failure(net, problem, runpp_options)
            for diagnostic in found:
                report.add(diagnostic)
            report.power_flow = {"built": True, "converged": False, **facts,
                                 "summary": "does not converge" + (f" ({direct.error})" if direct.error else "")}
            if options.get("init") == "flat":
                _flat_start(net, report, runpp_options)

    if verify:
        _verify(net, report, base_ok, base_losses, runpp_options)
    _settle(report)
    return report


def _flat_start(net: Any, report: Report, runpp_options: dict[str, Any]) -> None:
    potential, _, _, _ = shift_potentials(net)
    spread = max((abs(a) for a in potential.values()), default=0.0)
    if spread < 30.0:
        return
    retry = kernel_problem(copy.deepcopy(net), **{**runpp_options, "init": "dc"})
    helped = not isinstance(retry, BuildFailure) and plausible(retry, solve(retry))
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


def _verify(net: Any, report: Report, base_ok: bool, base_losses: float | None, runpp_options: dict[str, Any]) -> None:
    """Tries proposed fixes on copies of the network. A fix counts as verified
    if the power flow, which failed or gave implausible voltages before,
    converges to plausible voltages with it."""
    budget = MAX_VERIFICATIONS
    for diagnostic in report.sorted():
        for fix in diagnostic.fixes:
            if not fix.edits or fix.verified is not None or budget == 0:
                continue
            budget -= 1
            if diagnostic.code == "PU0102":
                # pandapower converges without the section; the test is whether it is back.
                trial = try_edits(net, fix.edits, must_supply=diagnostic.location.index, **runpp_options)
                fix.verified, fix.effect = trial.ok, trial.effect
                continue
            trial = try_edits(net, fix.edits, **runpp_options)
            if base_ok:
                # Convergence after the change proves nothing here. A wrong
                # phase shift in a loop shows as circulating power instead.
                if (diagnostic.code in ANGLE_CODES and trial.ok and base_losses and trial.losses_mw is not None
                        and trial.losses_mw < LOSS_RATIO * base_losses):
                    fix.verified = True
                    fix.effect = f"network losses fall from {base_losses:.4g} MW to {trial.losses_mw:.4g} MW"
                    diagnostic.confidence = min(1.0, diagnostic.confidence + 0.1)
                elif diagnostic.code in ANGLE_CODES and base_losses and trial.losses_mw is not None:
                    fix.verified = None
                    fix.effect = f"converges either way; network losses {base_losses:.4g} MW before, {trial.losses_mw:.4g} MW after"
                else:
                    fix.verified, fix.effect = None, "the power flow converges with and without this change"
                continue
            fix.verified, fix.effect = trial.ok, trial.effect
            if trial.ok:
                diagnostic.confidence = min(1.0, diagnostic.confidence + 0.3)
                if diagnostic.severity == "warning":
                    # What decides between failing and solving is not a warning.
                    diagnostic.severity = "error"
                if diagnostic.code == "PU0401":
                    diagnostic.cause = "the injections as a whole are far beyond the network: kilowatts entered as megawatts throughout"
        if diagnostic.code in SYMPTOMS:
            # A guess of the solver that did not work out is not worth printing.
            diagnostic.fixes = [fix for fix in diagnostic.fixes if fix.verified is not False]


def _settle(report: Report) -> None:
    """One cause, one finding: a culprit found by removal that a data check had
    already named is folded into that check, consequences of a swapped
    transformer are dropped, and what the solver saw becomes a note once a
    data error with a confirmed fix accounts for it. A switch that fuses two
    voltage levels also closes loops whose phase shifts cannot add up; those
    are its consequence."""
    by_place = {(d.location.table, d.location.index): d for d in report.diagnostics if d.code in ("PU0240", "PU0241")}
    swapped = {d.location.index for d in report.diagnostics if d.code == "PU0208"}
    fused = any(d.code == "PU0103" for d in report.diagnostics)
    kept = []
    for diagnostic in report.diagnostics:
        twin = by_place.get((diagnostic.location.table, diagnostic.location.index))
        if diagnostic.code == "PU0402" and twin is not None:
            twin.fixes.extend(fix for fix in diagnostic.fixes if fix.summary.startswith("to confirm"))
            twin.confidence = min(1.0, twin.confidence + 0.1)
            twin.severity = "error"
        elif diagnostic.code in ("PU0301", "PU0304") and swapped & {
                place.index for place in [diagnostic.location, *diagnostic.related] if place.table == "trafo"}:
            continue
        elif diagnostic.code == "PU0301" and fused:
            continue
        else:
            kept.append(diagnostic)
    report.diagnostics = kept

    # Two rules that point at the same cell are one finding.
    merged: list[Diagnostic] = []
    first_at: dict[tuple[str, int | None, str | None], Diagnostic] = {}
    for diagnostic in report.sorted():
        place = (diagnostic.location.table, diagnostic.location.index, diagnostic.location.column)
        first = first_at.get(place)
        if first is None or diagnostic.code in SYMPTOMS or first.code in SYMPTOMS:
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

    causes = [d for d in report.sorted() if d.code not in SYMPTOMS and d.code != "PU0102" and any(f.verified for f in d.fixes)]
    if not causes:
        return
    cause = causes[0]
    for diagnostic in report.diagnostics:
        if diagnostic.code in SYMPTOMS:
            diagnostic.severity = "note"
            diagnostic.fixes = []
            diagnostic.evidence.append(f"accounted for by {cause.code} at {cause.location}")
