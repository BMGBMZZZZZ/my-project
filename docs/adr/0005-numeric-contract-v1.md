# ADR-0005: Numeric contract, version 1

- Status: Accepted
- Date: 2026-11-30
- Deciders: core developer

## Context

The compile layer and the solve layer share one crate, `perunit-numeric`, and
nothing else ([ADR-0001](0001-layered-architecture.md)). Until now its content
was "version 0, will grow during M1". M1 has shown what a power flow on
pandapower's basic elements needs from it, and the diagnostics prototype has
shown what happens when the problem a tool analyses is not the problem that is
solved: it has to withhold its findings
([experiment](../../experiments/diagnostics/README.md), requirement 4).

The question: what is in the contract after M1, and what is the rule for
adding to it?

## Options

1. **Freeze what M1 uses, and make every later addition an amendment to this
   ADR.** The contract stays small and every solver feature has to say what
   numbers it needs before it is written.
2. **Put in now what M2 and M3 will probably need** (ZIP load coefficients,
   reactive limits, participation factors). Fewer changes later, at the price
   of fields no code reads and no test checks.
3. **Leave it open** until the solver features exist. Costs nothing today and
   lets the two layers grow private side channels.

## Decision

Option 1. Version 1 of the contract is:

| Type | What it is |
|---|---|
| `CscMatrix<T>` | a sparse matrix in compressed sparse column form, row indices sorted within a column, no duplicates |
| `BusType` | `Ref`, `Pv`, `Pq` |
| `PfProblem` | an AC power flow with constant-power injections: `base_mva`, `ybus`, `bus_types`, `s_sched`, `v_start` |
| `DcProblem` | a DC power flow: `b`, `p`, and the angles that are given |

Rules:

- **Per unit on the system base.** Everything is in per unit of
  `PfProblem::base_mva` and of the nominal voltage of each bus. Engineering
  units end at the compile layer.
- **Rows are positions.** Which bus of the user's network a row stands for is
  the compile layer's knowledge (`Provenance`), not the contract's.
- **Setpoints travel in the start vector.** Magnitude and angle at `Ref`
  buses, magnitude at `Pv` buses. A solver must not move them.
- **Sign.** `s_sched` is what is injected into the network: generation less
  load.
- **Several islands are one problem**, as long as each has a `Ref` bus. A
  solver reports an island without one by naming a row.
- **Shunts and branch charging are in `ybus`.** Whatever is linear in the
  voltage is in the matrix.
- **What a solver models is in the contract.** A solver must not take input
  that bypasses it, and the compile layer must not hand a solver a problem
  that stands for less than the network it was asked to compile: what the
  contract cannot express yet is an error of the compile layer that names
  the element.

Not in version 1, with the milestone that will bring each in by amending
this ADR:

| What | Why not yet | When |
|---|---|---|
| Reactive power limits of generators | they turn a power flow into a controlled one, which is the controller layer's subject | M2, with the controller layer |
| Distributed slack | needs participation factors and one more unknown | M3 at the earliest |
| Controls inside the Newton iteration (taps, limits as equations) | direction 6 of the exploration line, to be prototyped first | after its prototype |
| A continuation in the load level, a damped Newton step | services of the solve layer on the same `PfProblem`; they need no new data | M2 |

## Amendments

**2026-11-30, M2: voltage-dependent loads.** `PfProblem` gains `i_sched`: a
bus injects `i_sched[k] * |V[k]|` on top of `s_sched[k]`. It is the
constant-current share of loads; their constant-impedance share is linear
in the voltage and goes into `ybus`, as the contract already says. Empty
means none, so a problem without such loads is what it was. The Newton
solver adds the term to its mismatch and its slope to the diagonal of the
Jacobian; a test compares the Jacobian with finite differences with and
without it. How the shares of several loads at a bus combine is not the
contract's subject but the compile layer's (`LoadShares`).

**2026-11-30, M2: the fast-decoupled power flow.** A new type,
`DecoupledMatrices { b_p, b_q }`: the two constant matrices of the method.
They are not part of `PfProblem`: they steer an iteration and do not change
what is solved. The compile layer builds them, because which resistances,
shunts, ratios and phase shifts each leaves out is knowledge about branches,
which the solve layer does not have.

## Evidence

- Everything M1 computes passes through these four types and nothing else:
  the compile-level and end-to-end conformance tests
  (`tests/compile_conformance.rs`, `tests/results_conformance.rs`) build a
  `PfProblem` and a `DcProblem` from six pandapower networks and get
  pandapower's result tables.
- The dependency graph enforces the boundary: of the crates of this
  workspace, `perunit-solve` depends on `perunit-numeric` only
  (`cargo tree -p perunit-solve`); outside the workspace it depends on its
  linear algebra (faer, optionally KLU).
- The Python kernel entry point `perunit.newton_pf` is the same contract seen
  from Python: pandapower's own kernel inputs fit it without conversion.

## Consequences

- Adding a solver feature starts with a line in the table above.
- The compile layer keeps a list of what it refuses; each amendment shortens
  it. The diagnostics direction can rely on the problem being complete.
- The contract is not a stable public API yet: before 0.1 it may change with
  an ADR, after 0.1 with a version.

## Amendment 3 (2026-12-01): `FaultProblem`

For three-phase short-circuit currents ([ADR-0008](0008-short-circuit-before-archiving.md))
the contract gains `FaultProblem` and `CurrentSource`: the admittance
matrix of the passive network with every source behind its impedance, the
same matrix at the equivalent frequency of method C, the voltage factor and
the fault impedance of every row, and sources of current. As with the
power-flow problem, the solve layer learns nothing of what a row or an
admittance stands for. The correction factors of IEC 60909 are applied by
the compile layer before the problem exists.

## Amendment 4 (2026-12-03): the zero sequence of `FaultProblem`

For faults to earth ([ADR-0009](0009-unbalanced-faults-and-converter-models.md))
`FaultProblem` gains `zero_sequence: Option<ZeroSequence>`: the
zero-sequence admittance matrix, and for every row whether its part of that
network has a path to earth. Where it has none the matrix is singular and
the fault draws no current from the equivalent voltage source; what a path
to earth is, only the compile layer knows, so it says so rather than the
solve layer guessing from the matrix (a transformer's off-nominal ratio
leaves its rows' sums nonzero without any path to earth). The solve layer
returns the zero-sequence impedance at every fault, infinite where there
is no path; which kind of fault draws what from the impedances is the
caller's to say.

## Amendment 5 (2026-12-03): `SequenceProblem`

For the model of the behaviour of a network in a fault
([ADR-0009](0009-unbalanced-faults-and-converter-models.md)) the contract
gains a problem of its own, `SequenceProblem`: the zero-, positive- and
negative-sequence admittance matrices, which hold every linear part (the
impedances of sources, the internal admittance of grid-forming converters,
negative-sequence admittances, loads); for every sequence and row whether
its part of that network is tied to the reference; the currents the
internal voltages feed in; and the converters, each with its row, its
current limit, how its positive-sequence current comes about (grid-forming,
grid-following, fixed) and how it answers a negative-sequence voltage. A
fault is `SequenceFault`: a row, one of four kinds, and the impedance in
every faulted phase. As with Amendment 4, whether a part is tied to the
reference is said by the compile layer, which knows what each admittance
stands for, and not guessed from the matrices by the solve layer. The
converters' laws are part of the contract, since the solve layer has to
evaluate them: what they are is documented on the types, not on the
components behind them.
