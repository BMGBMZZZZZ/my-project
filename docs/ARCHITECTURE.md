# Architecture

perunit is built in layers. Data flows down from files to numbers and back up
from numbers to result tables; dependencies only ever point down.

The whiteboard version of this page:
<https://claude.ai/artifact/LWUps1FaETSyG2tqoqXkb2> (may require a login; where
the two differ, this file wins).

## Layers

```mermaid
flowchart TB
    study["Study layer: criteria, controls and rankings of one project<br/><code>python/perunit_study</code>"]
    subgraph API["1 · API layer"]
        py["Python (pyo3 + maturin)<br/><code>python/</code>"]
        wasm["WebAssembly (optional)"]
        io["File formats: pandapower JSON, MATPOWER<br/><code>perunit-io</code>"]
    end
    subgraph ORCH["Orchestration"]
        batch["5 · Batch: time series, N-1, scenarios<br/><code>perunit-batch</code>"]
        control["6 · Controllers: reactive limits (taps later)<br/><code>perunit-control</code>"]
    end
    model["2 · Model: component tables<br/><code>perunit-model</code>"]
    compile["3 · Compile: topology → bus merging → islands → Ybus, for a power flow<br/>and for a fault (IEC 60909); result tables<br/><code>perunit-compile</code>"]
    numeric(["numeric contract: PfProblem, FaultProblem, ...<br/><code>perunit-numeric</code>"])
    solve["4 · Solve: NR, FDPF, DC, faults; SparseLu trait<br/><code>perunit-solve</code>"]
    lu["faer (default, pure Rust) · KLU (optional feature)"]

    study --> py
    py --> batch
    py --> control
    wasm --> batch
    io --> model
    batch --> control
    batch --> compile
    batch --> solve
    control --> compile
    control --> solve
    compile --> model
    compile --> numeric
    solve --> numeric
    solve --> lu
```

The arrows say what a layer may use. Batch and controller are
*orchestration*: they decide what to compile and what to solve, in which
order and how often. The solve layer is at the bottom on purpose. It sees the
structures of the numeric contract and nothing else, so it cannot grow
knowledge about lines or transformers by accident
([ADR-0001](adr/0001-layered-architecture.md)). The study layer is a user of
the Python package and nothing in the engine knows it
([ADR-0009](adr/0009-study-layer.md)).

| # | Layer | Crate | Takes | Gives | Status |
|---|---|---|---|---|---|
| 1 | API | `perunit-io`, `python/` | files, Python objects | model tables; results as tables | readers for pandapower JSON (format 3) and MATPOWER cases; `perunit.runpp`, `rundcpp`, `calc_sc`, `calc_fault` on live pandapower networks, `newton_pf` on an assembled problem |
| 2 | Model | `perunit-model` | – | component tables in engineering units, pandapower column semantics | every element table of pandapower that the engine models, the characteristic tables, and `earthing` and `converter` of perunit's own ([ADR-0004](adr/0004-model-data-layout.md), [ADR-0010](adr/0010-extension-tables.md)) |
| 3 | Compile | `perunit-compile` | model tables | the problems of the contract + maps from matrix rows back to components; result tables from solutions | power flow, DC, fast-decoupled matrices; the network of a fault in one or three sequences, and at an operating point |
| – | Contract | `perunit-numeric` | – | `CscMatrix`, `BusType`, `PfProblem`, `DcProblem`, `DecoupledMatrices`, `FaultProblem`, `SequenceFaultProblem`, `LimitedFaultProblem` | version 1, amended ([ADR-0005](adr/0005-numeric-contract-v1.md)) |
| 4 | Solve | `perunit-solve` | the problems of the contract | bus voltages, currents of faults, convergence report, Jacobian and its factorization | Newton-Raphson (plain, damped, with a continuation in the load), fast-decoupled, DC, faults, faults with sources of limited current; where to look when a power flow is not solved, and whether a solution lies beyond a limit of the network |
| 5 | Batch | `perunit-batch` | a base case and a set of variations | results per variation | placeholder (M3) |
| 6 | Controller | `perunit-control` | problem, control laws | a network state in which controls are satisfied | reactive limits of generators, with their return to voltage control |

The facade crate `perunit` re-exports each layer as a module (`perunit::solve`,
`perunit::numeric`, ...).

## Crate dependencies

```mermaid
flowchart LR
    perunit --> batch[perunit-batch]
    perunit --> control[perunit-control]
    perunit --> io[perunit-io]
    batch --> compile[perunit-compile]
    batch --> solve[perunit-solve]
    control --> numeric[perunit-numeric]
    control --> solve
    io --> model[perunit-model]
    compile --> model
    compile --> numeric
    solve --> numeric
    solve -. "feature faer (default)" .-> faer
    solve -. "feature klu" .-> klu[klu_sys · C, LGPL]
    py[perunit-py] --> perunit
    testkit[perunit-testkit · dev only] --> numeric
```

The default build is pure Rust and needs no system libraries. Everything with
a licence other than MIT/Apache-style permissive is an opt-in feature
([ADR-0002](adr/0002-linear-solver.md)); `deny.toml` enforces the permissive
set for what licence metadata can see.

## The numeric contract

`perunit_numeric::PfProblem` is one steady-state AC problem in per-unit:

| Field | Meaning |
|---|---|
| `base_mva` | system base power; only used to convert results back to MW / Mvar |
| `ybus` | bus admittance matrix, `n × n`, compressed sparse column, sorted rows, validated once |
| `bus_types` | `Ref`, `Pv` or `Pq` per bus |
| `s_sched` | scheduled net injection per bus, generation minus load. P is used at PV and PQ buses, Q at PQ buses |
| `i_sched` | constant-current share of the loads per bus, or empty: its power is `i_sched` times the voltage magnitude. (A constant-impedance share is in `ybus`.) |
| `v_start` | start voltages. They also carry the setpoints: the full value at reference buses, the magnitude at PV buses |

A problem may contain several electrical islands as long as each has a
reference bus. Bus positions are positions in this problem, not pandapower
indices; the compile layer keeps the mapping.

The other problems of the contract: `DcProblem`; `DecoupledMatrices`, the two
constant matrices of a fast-decoupled power flow; `FaultProblem`, the network
a three-phase fault sees, with the voltage factor and the fault impedance of
every row and the converters as sources of current; `SequenceFaultProblem`,
the same with a matrix per sequence, of which the zero-sequence one has rows
only where such a current has a way to earth. The correction factors of
IEC 60909 are applied before a problem exists. The contract is version 1; what
it gains is written down as an amendment of
[ADR-0005](adr/0005-numeric-contract-v1.md).

## Inside the Newton kernel

- Polar coordinates, power mismatch. Unknowns: the angles of all non-reference
  buses, then the magnitudes of all PQ buses, each group in bus order.
  Equations: P mismatches of non-reference buses, then Q mismatches of PQ
  buses.
- `NewtonSolver::new` does everything that depends on structure only: unknown
  numbering, the Jacobian's sparsity pattern, the symbolic analysis of that
  pattern, all work arrays.
- `NewtonSolver::solve` then works in place: one pass over Ybus for currents
  and mismatch, a refill of the Jacobian values, numeric factorization, solve,
  update. The only memory that still grows is the LU factors' storage during
  the first factorizations of a solver; a repeated solve allocates nothing
  (checked by `crates/perunit-solve/tests/allocations.rs`).
- Before every solve the kernel checks that each group of buses connected
  through non-zero admittances contains a reference bus, and names the island
  or the isolated bus if not.
- The solver is reusable for any problem with the same bus types and Ybus
  pattern (new injections, new setpoints, new admittance values). This is the
  hook the batch layer will use.
- Linear algebra goes through the `SparseLu` trait: `analyze` once per
  pattern, `factorize` per matrix, `solve_in_place`, and
  `solve_transpose_in_place` for adjoint sensitivities.

## Conventions aligned with pandapower

Compatibility means reproducing pandapower's results, so its conventions are
ours unless an ADR says otherwise. What has been pinned down so far:

| Topic | Convention | Source |
|---|---|---|
| Convergence test | infinity norm of the per-unit power mismatch, strict `<` | `pypower/newtonpf.py`, pandapower 3.5.6; at a bus below half its nominal voltage perunit takes the current that is missing ([M2.md](reports/M2.md), difference 33) |
| `tolerance_mva` | compared with the **per-unit** mismatch, not divided by the base power. With `sn_mva = 100` the default 1e-8 is 1e-6 MVA | same, except that a mismatch the rounding of double precision explains counts as none ([M2.md](reports/M2.md), difference 23); [ADR-0003](adr/0003-conformance-strategy.md) |
| Default start vector | DC power-flow angles, 1.0 p.u. at PQ buses, setpoints at generator buses (`init="dc"` for Newton-Raphson) | `run_newton_raphson_pf.py` |
| Why no start from 0° everywhere | `mv_oberrhein` has 110/20 kV transformers with a 150° vector-group shift; from 0° everywhere plain Newton diverges. The start vector has to carry phase shifts, and `init="flat"` has them too, unlike pandapower's ([M2.md](reports/M2.md), difference 21) | `crates/perunit-solve/tests/reference_cases.rs` |
| Islands without a reference | should not reach the solver, and the kernel refuses them by name (`IslandWithoutReference`, `IsolatedBus`). Without that check a floating island whose start satisfies its equations looks converged | `crates/perunit-solve/src/newton.rs`, `python/tests/test_kernel.py` |
| Open line switches | pandapower inserts auxiliary buses (`mv_oberrhein`: 179 buses become 185 matrix rows) | `kernel.json` of that case |
| Voltage angles | degrees in tables, radians inside; `calculate_voltage_angles=True` (pandapower 3.x default) | `runpp` signature |

The rest (transformer model and tap changers, `df`, `parallel`, shunts, the
split between machines at one bus, the merging of buses) is in the reports
[M1](reports/M1.md) and [M2](reports/M2.md), and in the conformance tests.

For short circuits the order is another: where pandapower and IEC 60909-0
differ, as far as the standard can be quoted, perunit follows the standard
([ADR-0003, amendment](adr/0003-conformance-strategy.md#amendment-2026-12-29)).
The differences are numbered in [M2S.md](reports/M2S.md) and listed in
[S.md](reports/S.md).

## Repository map

```
crates/            one crate per layer, plus the contract and the test kit
src/               the facade crate `perunit`
tests/             tests from a network to its results, in Rust
python/            Python package (pyo3 + maturin), and perunit_study on top of it
validation/        pandapower reference generator and the committed reference
benches/           criterion benches; Python comparison against other tools
examples/          runnable examples
experiments/       time-boxed prototypes with a written conclusion each
docs/              this file, ROADMAP.md, adr/, reports/; study/ (in Chinese)
xtask/             `cargo xtask check`; every CI job is one of its steps
```
