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

## Amendment 4 (accepted 2026-12-18): `SequenceFaultProblem`

For line-to-earth, line-to-line and line-to-line-to-earth faults the
contract gains `SequenceFaultProblem` and `FaultKind`: the admittance
matrices of the positive, the negative and the zero-sequence network, the
voltage factor and the fault impedance of every row. The compile layer
fills it from `perunit_compile::sequence::SequenceNetworks`; the solve
layer reads it in `perunit_solve::fault::solve_unbalanced`.

- **The positive-sequence matrix is the one of `FaultProblem`**, entry by
  entry, and so is the matrix at the equivalent frequency of method C. A
  three-phase fault computed from either is the same. The factor for the
  peak current of an unbalanced fault is that of the three-phase fault at
  the same place, so the other sequences need no second matrix.
- **The negative-sequence matrix is a matrix of its own**, not assumed
  equal: a machine may have another reactance in it.
- **The zero-sequence matrix has rows only where zero-sequence current has
  a path to earth.** A map gives its row for every row of the problem, or
  none. Where there is none the zero-sequence impedance is infinite: a
  solver does not get a matrix that was made regular with small numbers.
- **Vector groups are not in the matrices.** Every sequence is computed
  without the phase shifts of transformers. The compile layer keeps, per
  row, the angle by which positive-sequence quantities are turned (the
  negative sequence by the opposite angle) and applies it when it turns
  sequence quantities into phase quantities. A solver never sees it.
- Whether a part of a network is earthed, and through what, is the compile
  layer's knowledge. The solve layer sees three matrices and a map.
- **The impedance of the fault itself is in every sequence**: a fault
  impedance in each faulted line, as the three-phase calculation and
  pandapower have it.
- **Current sources are not read.** What converters feed into an
  unbalanced fault is not modelled; the compile layer hands over a
  problem without them, and says so. (No longer so since amendment 5.)

## Amendment 5 (2026-12-29): current sources in every kind of fault

The audit of the short-circuit calculation (see [ADR-0008](0008-short-circuit-before-archiving.md),
amendment of the same day) changed what the solve layer gives back, not what
it is given:

- **Current sources are read for unbalanced faults too.** They feed the
  positive sequence and are open in the two others. This replaces the last
  point of amendment 4. In a positive-sequence network every current source
  raises a voltage at the row of the fault; that voltage adds to the one
  that drives the fault, and every sequence current grows in proportion.
  The solver returns those voltages once per problem (`SourceVoltages`), for
  three-phase and for unbalanced faults alike.
- **What current sources add is returned twice**: as phasors, which the
  currents of branches need, and with the share of every source counted by
  its magnitude, `sum |Z_kj| I_j / |Z_kk|`, which is how IEC 60909-0 writes
  the sum. The solver does one solve per row that has a source, so the sum
  by magnitude is exact also where the admittance matrix is not symmetrical.
- **The impedance of the fault itself is one at the network's frequency.**
  Method C scales its reactance by `frequency_ratio` like every other. Where
  the impedance at the fault has no positive reactance the method has no
  factor, and `R/X` is NaN.

## Amendment 6 (2026-12-29): `LimitedFaultProblem`

Faults from an operating point whose sources carry a limited current
([ADR-0011](0011-faults-from-an-operating-point.md)) are neither a
`FaultProblem` nor a `SequenceFaultProblem`: what drives them is the voltage
before the fault at every row, and their sources are functions, not numbers.
The contract gains `LimitedFaultProblem`, and with it what solving one gives
back, `LimitedFault`, because the compile layer writes tables from it and
must not depend on the solve layer (ADR-0001).

- **Admittances only.** `y1`, and `negative` and `zero` as `SequenceMatrix`:
  a matrix of the rows from which the current of that sequence has a way
  back, and for every row of the problem its row in it. Amendment 4 has this
  for the zero sequence; in an island without machines it is needed for the
  negative one too. No equivalent source, no voltage factor: superposition
  needs the state before the fault, `before`, and nothing else. (Since
  2026-12-31 both matrices also have the rows of a part in which a current
  circulates without any returning, [K4](../reports/K4.md). They are singular
  there, and `none_returns` says so row by row. A solver gives the voltages that
  go without a current from outside, times an impedance beside which every other
  one is nothing: a fault draws none, and sets how high they are.)
- **The limited sources are not in the matrices**, not even with the
  impedance they have below their limit. The solver adds it, since it is part
  of the same law as the limit. A law is an enumeration of two
  (`VoltageBehindImpedance`, `VoltageSupport`), not a trait: the solver needs
  the derivatives, and a problem stays data that can be compared and written
  down.
- **A held voltage needs a reactance.** `y1` of `VoltageBehindImpedance` is
  finite. A voltage held at the row itself could not be given up when the
  limit is reached.
- **Vector groups** may be in the matrices or beside them in `shift`, as the
  caller has them. The limit is one of line currents, which depend on the
  angle between the sequences, so the solver has to know it.
- **No solution is a result**, not an error: `LimitedFault::converged`. The
  laws can be such that there is none.
- `FaultError::Singular` names a row of the problem also where the matrix
  that is singular holds some of the rows only.

## Amendment 7 (2026-12-30): what is observed, and what comes back

What every source feeds into a fault is wanted now: as a result for one
fault, and for a breaking current with a fault at every bus. The contract
changes for it, and drops what had only been carried around:

- **`observed`** names the rows at which it is wanted what a fault does to
  the voltage. Before, an argument of the solver kept whole columns of the
  impedance matrix or none. The currents of the sources need the rows of the
  sources only, and with a fault at every bus of a large network whole
  columns would not fit into memory.
- **The equivalent frequencies are a list** of a ratio and a matrix each
  (`EquivalentFrequency`), and the solver gives one `R/X` for each. There was
  exactly one, for the peak current. Where no factor is asked for there is
  none now, and a calculation of `I"k` alone factorizes one matrix, not two.
- **What solving gives back is part of the contract**: `FaultStudy`,
  `UnbalancedStudy` and what they are made of, like `LimitedFault` since
  amendment 6. The compile layer writes the tables from it and must not
  depend on the solve layer ([ADR-0001](0001-layered-architecture.md)). Until
  now whoever called both copied the values from the structures of one layer
  to equal ones of the other.
- **Every current source has its current back**, in the order of
  `current_sources`, with the angle it was given or took: no longer their sum
  per row.

## Amendment 8 (2026-12-30): other frequencies are complex, and the solver says what is seen there

The d.c. component of a fault was estimated from `R/X` at an equivalent
frequency, which can miss it by a third
([M2S.md](../reports/M2S.md#breaking-current)). It can be solved for with
nothing but more matrices of the same network, at complex frequencies. Of
amendment 7 this replaces the second point:

- **`OtherFrequency` in place of `EquivalentFrequency`**: its `ratio` to the
  frequency of the network is a complex number, `s / (j omega)`. A reactance is
  scaled by it, and what a matrix stands for stays the business of the compile
  layer: an equivalent frequency of method C is a real ratio, a term of a
  Laplace transform a complex one.
- **The solver gives what a fault sees there** (`AtOtherFrequency`): the
  impedance, and at the rows of `observed_at_other_frequencies` the entries of
  the impedance matrix, from which the share of a single source follows. Before,
  it gave one `R/X`, which is a conclusion and not a solution: whether an
  impedance is one of resistances and inductances, and what becomes of it, is
  now decided where the standard is applied.
- **What is observed there is asked for separately**, since it is needed for one
  fault with the currents of the sources and not with a fault at every bus.

Every other frequency costs a factorization, and a solution per fault. `I"k` alone
has none, the peak and the thermal equivalent current one, the breaking current
four more. With a fault at every one of 9,241 buses (case9241pegase) that is 5 s,
11 s and 35 s. For one fault with the currents of the sources there are 42 more,
for the whole course of the d.c. component of every source, and 87 beside a phase
shifter, where the conjugate frequencies count too. One of these 9,241 buses then
takes 1.3 s, and 0.3 s for `I"k` alone; one of case118 10 ms and 4 ms. The matrices
have one pattern, which is analysed once, and are factorized one after the other, so
that none has to be kept.
