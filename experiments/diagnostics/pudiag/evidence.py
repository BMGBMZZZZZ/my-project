"""What the solver can tell about a power flow that fails.

Three questions, in order: how far is the network from having a solution, where
does it give way, and is there one element without which it solves?
"""

from __future__ import annotations

import copy
from typing import Any

import numpy as np

from .model import Diagnostic, Edit, Fix, Location
from .network import (BuildFailure, Problem, apparent_power, bus_label, elements_between, in_service,
                      kernel_problem, plausible, solve, unloaded_start)

#: A drop of voltage magnitude across one branch worth naming, p.u.
STEEP = 0.15


def loadability(problem: Problem, start_vector: np.ndarray | None = None) -> dict[str, Any]:
    """Follows the solution from no load upwards: all injections are scaled
    by a factor between 0 and 1, each solve started from the previous one."""
    start = solve(problem, sbus=np.zeros_like(problem.sbus), v0=start_vector)
    if not start.converged:
        return {"factor": None, "detail": start.error or "Newton does not converge"}
    vm = np.abs(start.v)
    if vm.min() < 0.5 or vm.max() > 1.5:
        return {"factor": None, "v": start.v,
                "detail": f"the power flow converges to voltages from {vm.min():.2f} to {vm.max():.2f} p.u."}
    factor, step = 0.0, 0.25
    trail = [(0.0, start.v)]
    while factor < 1.0 and step >= 1.0 / 8192.0:
        trial = min(1.0, factor + step)
        previous = trail[-1][1]
        solution = solve(problem, sbus=trial * problem.sbus, v0=previous, max_iterations=15)
        # A jump is a switch to another solution branch, not a step along this one.
        if (solution.converged and np.abs(solution.v).min() > 0.2
                and np.abs(np.abs(solution.v) - np.abs(previous)).max() < 0.3):
            factor = trial
            trail.append((trial, solution.v))
        else:
            step /= 2.0
    return {"factor": factor, "trail": trail}


def weakest_rows(trail: list[tuple[float, np.ndarray]], count: int = 5) -> list[tuple[int, float, float]]:
    """Rows whose voltage magnitude falls fastest with load near the limit:
    (row, voltage at the limit, drop in p.u. per unit of load factor)."""
    if len(trail) < 2:
        return []
    (f0, v0), (f1, v1) = trail[-2], trail[-1]
    rate = (np.abs(v0) - np.abs(v1)) / max(f1 - f0, 1e-12)
    order = np.argsort(-rate)[:count]
    return [(int(row), float(abs(v1[row])), float(rate[row])) for row in order]


def steepest_branch(net: Any, problem: Problem, v: np.ndarray) -> tuple[list[tuple[str, int]], float, float] | None:
    """The line or transformer across which the voltage magnitude changes
    most: (elements, magnitude at one end, at the other), higher end first."""
    y = problem.ybus.tocoo()
    upper = y.row < y.col
    rows, cols = y.row[upper], y.col[upper]
    if rows.size == 0:
        return None
    vm = np.abs(v)
    drop = np.abs(vm[rows] - vm[cols])
    named = elements_between(net, problem)
    for k in np.argsort(-drop)[:20]:
        if drop[k] < STEEP:
            break
        elements = named.get(frozenset((int(rows[k]), int(cols[k]))))
        if elements:
            ends = sorted((float(vm[rows[k]]), float(vm[cols[k]])), reverse=True)
            return elements, ends[0], ends[1]
    return None


def _describe(branch: tuple[list[tuple[str, int]], float, float]) -> str:
    elements, high, low = branch
    names = " and ".join(f"{table}[{index}]" for table, index in elements[:3])
    return f"the voltage falls from {high:.2f} to {low:.2f} p.u. across {names}"


def _bus_of_row(problem: Problem, row: int) -> int | None:
    buses = problem.buses_of_row.get(row)
    return buses[0] if buses else None


def explain_failure(net: Any, problem: Problem, runpp_options: dict[str, Any]) -> tuple[list[Diagnostic], dict[str, Any]]:
    """Diagnostics for a problem on which the Newton iteration failed."""
    found: list[Diagnostic] = []
    limit = loadability(problem, unloaded_start(net, problem, **runpp_options))
    if limit["factor"] is None:
        diagnostic = Diagnostic(
            "PU0403", "error", "Newton finds no acceptable state even with every load and generator removed",
            Location("bus"), evidence=["with all injections set to zero: " + limit["detail"]],
            cause="the trouble is in the network itself, not in the loads (impedances, capacitances, voltage "
                  "setpoints, phase shifts), or the network is too ill-conditioned for an undamped Newton iteration",
            confidence=0.6,
        )
        branch = steepest_branch(net, problem, limit["v"]) if "v" in limit else None
        if branch:
            diagnostic.evidence.append(_describe(branch))
            diagnostic.related = [Location(table, index) for table, index in branch[0][:3]]
        return [diagnostic], {"loadability": None}

    factor = limit["factor"]
    v_limit = limit["trail"][-1][1]
    if factor >= 1.0:
        vm = np.abs(v_limit)
        found.append(Diagnostic(
            "PU0404", "warning", "a solution exists, but Newton does not reach it from the given start",
            Location("bus"),
            evidence=["raising all injections gradually from the no-load state arrives at a solution with voltages "
                      f"from {vm.min():.3f} to {vm.max():.3f} p.u.; the direct attempt from the start vector does not"],
            cause="a start vector far from the solution",
            confidence=0.7,
        ))
        return found, {"loadability": 1.0}

    weak = weakest_rows(limit["trail"])
    focus = weak[0][0] if weak else int(np.argmin(np.abs(v_limit)))
    focus_bus = _bus_of_row(problem, focus)
    share = f"{factor:.0%}" if factor >= 0.1 else f"{factor:.2%}"
    evidence = [f"with all injections scaled together, starting from no load, the network solves up to {share} of what is specified"]
    if weak:
        named = []
        for row, voltage, _ in weak[:3]:
            bus = _bus_of_row(problem, row)
            named.append(f"{'bus ' + str(bus) if bus is not None else 'an auxiliary node'} ({voltage:.2f} p.u.)")
        evidence.append("at that point the voltage gives way first at " + ", ".join(named))
    limit_found = Diagnostic(
        "PU0401", "error", f"no power flow solution was found beyond {share} of the specified injections",
        Location("bus", focus_bus), context=bus_label(net, focus_bus) if focus_bus is not None else None,
        evidence=evidence, confidence=0.55,
    )
    branch = steepest_branch(net, problem, v_limit)
    if branch:
        limit_found.evidence.append(_describe(branch))
        limit_found.related = [Location(table, index) for table, index in branch[0][:3]]
    if factor < 0.02:
        # Three orders of magnitude too much everywhere is a unit, not a load.
        everything = []
        for table in ("load", "sgen"):
            for index, row in in_service(net[table]).iterrows():
                everything.append(Edit(table, int(index), "p_mw", float(row.p_mw) / 1000.0))
                if row.q_mvar != 0:
                    everything.append(Edit(table, int(index), "q_mvar", float(row.q_mvar) / 1000.0))
        if everything:
            limit_found.fixes.append(Fix("divide p_mw and q_mvar of every load and static generator by 1000", everything))
    found.append(limit_found)

    # Is there one element without which it solves? Try the largest injections,
    # those near the weak spot first.
    weight = np.zeros(problem.n)
    for row, _, rate in weak:
        weight[row] = max(rate, 0.0)
    if weight.max() > 0:
        weight /= weight.max()
    candidates = []
    for table in ("load", "sgen", "gen"):
        rows = in_service(net[table])
        size = apparent_power(rows)
        for index, row in rows.iterrows():
            position = problem.row_of_bus.get(int(row.bus))
            if position is not None and size.at[index] > 0:
                candidates.append((float(size.at[index]) * (1.0 + weight[position]), table, int(index)))
    for _, table, index in sorted(candidates, reverse=True)[:6]:
        trial = copy.deepcopy(net)
        trial[table].at[index, "in_service"] = False
        rebuilt = kernel_problem(trial, **runpp_options)
        if isinstance(rebuilt, BuildFailure):
            continue
        solution = solve(rebuilt)
        if not plausible(rebuilt, solution):
            continue
        row = net[table].loc[index]
        size = float(apparent_power(net[table].loc[[index]]).iloc[0])
        peers = apparent_power(in_service(net[table]).drop(index))
        peers = peers[peers > 0]
        ratio = size / float(peers.median()) if len(peers) >= 5 else None
        slip = bool(ratio and 100 <= ratio <= 20000)
        vm = np.abs(solution.v)
        outcome = f"power flow converges in {solution.iterations} steps, voltages {vm.min():.3f} to {vm.max():.3f} p.u."
        diagnostic = Diagnostic(
            "PU0402", "error", f"without {table}[{index}] the power flow converges",
            Location(table, index, "p_mw"), value=float(row.p_mw), unit="MW", context=bus_label(net, int(row.bus)),
            evidence=[f"it is {size:.4g} MVA" + (f", {ratio:.0f} times the median of its peers" if ratio else "")],
            cause="kilowatts entered as megawatts" if slip else "more than this part of the network can carry",
            fixes=[Fix(f"to confirm, take {table}[{index}] out of service",
                       [Edit(table, index, "in_service", False)], verified=True, effect=outcome)],
            confidence=0.9,
        )
        if slip:
            edits = [Edit(table, index, "p_mw", float(row.p_mw) / 1000.0)]
            if "q_mvar" in net[table].columns and row.get("q_mvar", 0) != 0:
                edits.append(Edit(table, index, "q_mvar", float(row.q_mvar) / 1000.0))
            diagnostic.fixes.insert(0, Fix("divide by 1000", edits))
        found.append(diagnostic)
        break
    return found, {"loadability": factor}


def implausible_results(net: Any, problem: Problem, v: np.ndarray) -> list[Diagnostic]:
    """A power flow that converges to voltages nobody would operate at."""
    vm = np.abs(v)
    off = np.flatnonzero((vm < 0.8) | (vm > 1.2))
    if off.size == 0:
        return []
    worst = int(off[np.argmax(np.abs(vm[off] - 1.0))])
    bus = _bus_of_row(problem, worst)
    buses = [b for row in off for b in problem.buses_of_row.get(int(row), [])]
    diagnostic = Diagnostic(
        "PU0501", "error", f"the power flow converges, but {off.size} node(s) are outside 0.8 to 1.2 p.u.",
        Location("bus", bus), value=float(vm[worst]), unit="p.u.",
        context=bus_label(net, bus) if bus is not None else None,
        related=[Location("bus", b) for b in buses[:5] if b != bus],
        evidence=[f"voltages range from {vm.min():.3f} to {vm.max():.3f} p.u.",
                  "a converged result is not a correct one: such voltages usually point at wrong data, not at an operating state"],
        confidence=0.6,
    )
    branch = steepest_branch(net, problem, v)
    if branch:
        diagnostic.evidence.append(_describe(branch))
        diagnostic.related = [Location(table, index) for table, index in branch[0][:3]] + diagnostic.related
    return [diagnostic]
