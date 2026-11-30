"""The prototype's window onto pandapower.

perunit has no importer for pandapower networks yet, so pandapower itself
builds the numeric problem here: :func:`kernel_problem` runs ``runpp`` up to
the doorstep of pandapower's Newton kernel and takes what it was about to hand
over. Everything else in this module reads the user's tables.
"""

from __future__ import annotations

import copy
import warnings
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandapower as pp
import pandapower.pf.run_newton_raphson_pf as nr_module
import pandapower.topology as top
import scipy.sparse as sp

import perunit

#: How pandapower is asked to build the problem unless the caller says otherwise.
RUNPP_DEFAULTS: dict[str, Any] = {
    "algorithm": "nr",
    "calculate_voltage_angles": True,
    "init": "dc",
    "tolerance_mva": 1e-8,
    "max_iteration": 10,
    "numba": False,
    "lightsim2grid": False,
}


class _Captured(Exception):
    """Raised inside pandapower's kernel call to stop there."""


@dataclass
class Problem:
    """What pandapower would have handed to its Newton kernel."""

    ybus: sp.csc_matrix
    sbus: np.ndarray
    v0: np.ndarray
    ref: np.ndarray
    pv: np.ndarray
    pq: np.ndarray
    base_mva: float
    #: pandapower bus index -> row; buses that pandapower dropped are absent.
    row_of_bus: dict[int, int]
    #: row -> pandapower bus indices (several if fused by closed switches;
    #: none for auxiliary rows such as the open end of a switched line).
    buses_of_row: dict[int, list[int]]

    @property
    def n(self) -> int:
        return self.ybus.shape[0]


@dataclass
class BuildFailure:
    """pandapower failed, or returned, before its kernel was reached."""

    kind: str
    message: str


@dataclass
class Solution:
    v: np.ndarray | None
    converged: bool
    iterations: int
    mismatch_pu: float
    error: str | None = None


def kernel_problem(net: Any, **runpp_options: Any) -> Problem | BuildFailure:
    """Builds the numeric problem of ``net`` with pandapower. Mutates ``net``
    the way ``runpp`` does, so pass a copy."""
    options = {**RUNPP_DEFAULTS, **runpp_options}
    captured: dict[str, Any] = {}
    original = nr_module.newtonpf

    def tap(Ybus, Sbus, V0, ref, pv, pq, ppci, *_args, **_kwargs):
        captured.update(
            ybus=sp.csc_matrix(Ybus, copy=True),
            sbus=np.array(Sbus, dtype=complex),
            v0=np.array(V0, dtype=complex),
            ref=np.atleast_1d(np.array(ref, dtype=np.int64)),
            pv=np.atleast_1d(np.array(pv, dtype=np.int64)),
            pq=np.atleast_1d(np.array(pq, dtype=np.int64)),
            base_mva=float(ppci["baseMVA"]),
        )
        raise _Captured

    nr_module.newtonpf = tap
    try:
        with warnings.catch_warnings(), np.errstate(all="raise"):
            warnings.simplefilter("ignore")
            pp.runpp(net, **options)
    except _Captured:
        pass
    except Exception as err:  # noqa: BLE001 - whatever pandapower raises is the finding
        return BuildFailure(type(err).__name__, str(err).strip() or type(err).__name__)
    finally:
        nr_module.newtonpf = original
    if not captured:
        return BuildFailure(
            "Bypassed", "pandapower returned without entering its solver: no PV or PQ bus was left"
        )

    n = captured["ybus"].shape[0]
    lookup = np.asarray(net._pd2ppc_lookups["bus"])
    row_of_bus: dict[int, int] = {}
    buses_of_row: dict[int, list[int]] = {}
    for bus in net.bus.index:
        row = int(lookup[bus]) if bus < len(lookup) else -1
        if 0 <= row < n:
            row_of_bus[int(bus)] = row
            buses_of_row.setdefault(row, []).append(int(bus))
    return Problem(row_of_bus=row_of_bus, buses_of_row=buses_of_row, **captured)


def solve(
    problem: Problem,
    sbus: np.ndarray | None = None,
    v0: np.ndarray | None = None,
    tolerance_pu: float = 1e-8,
    max_iterations: int = 20,
) -> Solution:
    """Runs perunit's Newton kernel on the problem."""
    try:
        result = perunit.newton_pf(
            problem.ybus,
            problem.sbus if sbus is None else sbus,
            problem.v0 if v0 is None else v0,
            problem.ref,
            problem.pv,
            problem.pq,
            tolerance_pu=tolerance_pu,
            max_iterations=max_iterations,
        )
    except (ValueError, perunit.SolverError) as err:
        return Solution(None, False, 0, float("nan"), str(err))
    return Solution(result.v, result.converged, result.iterations, result.mismatch_pu)


def plausible(problem: Problem, solution: Solution, low: float = 0.8, high: float = 1.2) -> bool:
    """Converged, and every voltage magnitude within a generous band."""
    if not solution.converged or solution.v is None:
        return False
    vm = np.abs(solution.v)
    return bool(vm.min() >= low and vm.max() <= high)


def unloaded_start(net: Any, problem: Problem, **runpp_options: Any) -> np.ndarray:
    """Start vector for the network with nothing connected: pandapower's own
    start for a copy of ``net`` in which every load and generator is scaled to
    zero. Setpoint magnitudes and transformer phase shifts are in it, and no
    injection data can spoil it. Falls back to the given start vector."""
    unloaded = copy.deepcopy(net)
    for table in ("load", "sgen", "gen", "storage"):
        if table in unloaded and len(unloaded[table]) and "scaling" in unloaded[table].columns:
            unloaded[table]["scaling"] = 0.0
    rebuilt = kernel_problem(unloaded, **{**runpp_options, "init": "dc"})
    if isinstance(rebuilt, BuildFailure) or rebuilt.n != problem.n:
        return problem.v0
    return rebuilt.v0


def losses_mw(problem: Problem, v: np.ndarray) -> float:
    """Active power the network itself consumes at voltages ``v``."""
    return float(problem.base_mva * np.real(np.vdot(problem.ybus @ v, v)))


@dataclass
class Trial:
    """Outcome of a power flow on an edited copy of the network."""

    ok: bool
    effect: str
    losses_mw: float | None = None


def try_edits(net: Any, edits: list[Any], must_supply: int | None = None, **runpp_options: Any) -> Trial:
    """Applies edits to a copy of ``net`` and reports whether the power flow
    then converges to plausible voltages. With ``must_supply``, that bus also
    has to be part of the solved network afterwards."""
    trial = copy.deepcopy(net)
    for edit in edits:
        trial[edit.table].at[edit.index, edit.column] = edit.value
    problem = kernel_problem(trial, **runpp_options)
    if isinstance(problem, BuildFailure):
        return Trial(False, f"pandapower still fails: {problem.kind}: {problem.message}")
    if must_supply is not None and must_supply not in problem.row_of_bus:
        return Trial(False, f"bus {must_supply} is still not supplied")
    solution = solve(problem)
    if not solution.converged:
        return Trial(False, "the power flow still does not converge")
    vm = np.abs(solution.v)
    effect = f"power flow converges in {solution.iterations} steps, voltages {vm.min():.3f} to {vm.max():.3f} p.u."
    if must_supply is not None:
        effect = f"bus {must_supply} is supplied again; " + effect
    return Trial(plausible(problem, solution), effect, losses_mw(problem, solution.v))


def elements_between(net: Any, problem: Problem) -> dict[frozenset, list[tuple[str, int]]]:
    """Pairs of rows of the numeric problem -> the lines and transformers that join them."""
    pairs: dict[frozenset, list[tuple[str, int]]] = {}
    for table, a, b in (("line", "from_bus", "to_bus"), ("trafo", "hv_bus", "lv_bus")):
        rows = in_service(net[table])
        for index, x, y in zip(rows.index, rows[a], rows[b]):
            row_a, row_b = problem.row_of_bus.get(int(x)), problem.row_of_bus.get(int(y))
            if row_a is not None and row_b is not None and row_a != row_b:
                pairs.setdefault(frozenset((row_a, row_b)), []).append((table, int(index)))
    return pairs


def graph(net: Any):
    """The network as pandapower's topology module sees it: in-service
    elements, open switches respected."""
    return top.create_nxgraph(net, respect_switches=True)


def bus_label(net: Any, bus: int) -> str:
    row = net.bus.loc[bus]
    name = row.get("name")
    named = f' "{name}"' if isinstance(name, str) and name and name != str(bus) else ""
    return f"bus {bus}{named}, {row.vn_kv:g} kV"


def in_service(table: Any) -> Any:
    return table[table.in_service.astype(bool)] if "in_service" in table.columns else table


def apparent_power(table: Any) -> Any:
    """|S| in MVA of every row of an injection table, scaling applied."""
    scaling = table.scaling if "scaling" in table.columns else 1.0
    q = table.q_mvar if "q_mvar" in table.columns else 0.0
    return np.hypot(table.p_mw.astype(float), np.asarray(q, dtype=float)) * scaling
