# Architecture

perunit is built in layers. Data flows down from files to numbers and back up
from numbers to result tables; dependencies only ever point down.

The whiteboard version of this page:
<https://claude.ai/artifact/LWUps1FaETSyG2tqoqXkb2> (may require a login; where
the two differ, this file wins).

## Layers

```mermaid
flowchart TB
    subgraph API["1 · API layer"]
        py["Python (pyo3 + maturin)<br/><code>python/</code>"]
        wasm["WebAssembly (optional)"]
        io["File formats: pandapower JSON, MATPOWER<br/><code>perunit-io</code>"]
    end
    subgraph ORCH["Orchestration"]
        batch["5 · Batch: time series, N-1, scenarios<br/><code>perunit-batch</code>"]
        control["6 · Controllers: taps, reactive limits<br/><code>perunit-control</code>"]
    end
    model["2 · Model: component tables<br/><code>perunit-model</code>"]
    compile["3 · Compile: topology → bus merging → islands → Ybus<br/><code>perunit-compile</code>"]
    numeric(["numeric contract: PfProblem<br/><code>perunit-numeric</code>"])
    solve["4 · Solve: NR, FDPF, DC; SparseLu trait<br/><code>perunit-solve</code>"]
    lu["faer (default, pure Rust) · KLU (optional feature)"]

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

Batch and controller are *orchestration*: they decide what to compile and what
to solve, in which order and how often. The solve layer is at the bottom on
purpose. It sees a `PfProblem` and nothing else, so it cannot grow knowledge
about lines or transformers by accident ([ADR-0001](adr/0001-layered-architecture.md)).

| # | Layer | Crate | Takes | Gives | Status |
|---|---|---|---|---|---|
| 1 | API | `perunit-io`, `python/` | files, Python objects | model tables; results as tables | pandapower JSON reader (format 3) and MATPOWER case reader; Python: `runpp`, `rundcpp`, `calc_sc`, kernel-level `newton_pf` |
| 2 | Model | `perunit-model` | – | component tables in engineering units, pandapower column semantics | tables for every element the compile layer covers, switches, three-winding transformers, storages, motors, DC lines and wards among them ([ADR-0004](adr/0004-model-data-layout.md)) |
| 3 | Compile | `perunit-compile` | model tables | `PfProblem` + maps from matrix rows back to components | done for power flow (M1, M2) and for three-phase faults (M2S) |
| – | Contract | `perunit-numeric` | – | `CscMatrix`, `BusType`, `PfProblem`, `DcProblem`, the fast-decoupled and fault problems | version 1 ([ADR-0005](adr/0005-numeric-contract-v1.md)) and its amendments |
| 4 | Solve | `perunit-solve` | `PfProblem` | bus voltages, convergence report, Jacobian and its factorization | Newton-Raphson with step control, fast decoupled, DC, continuation in the load level, three-phase fault currents |
| 5 | Batch | `perunit-batch` | a base case and a set of variations | results per variation | placeholder (M3) |
| 6 | Controller | `perunit-control` | network, control laws | a network state in which controls are satisfied | reactive limits of generators; nothing else |

The facade crate `perunit` re-exports each layer as a module (`perunit::solve`,
`perunit::numeric`, ...).

Above all of this, and not a layer of the engine, is the study layer: the
Python package `perunit_study` ([ADR-0009](adr/0009-study-layer.md)). It
reaches the kernel through the Python API only (`runpp`, `calc_sc`) and
holds what a study needs and a solver does not: scenarios and operating
modes, control loops around a solve (tap changers, capacitors, droop off
grid), criteria. The batch layer in Rust is still a placeholder; the batch
loops that exist are the study layer's, in Python.

## Crate dependencies

```mermaid
flowchart LR
    perunit --> batch[perunit-batch]
    perunit --> control[perunit-control]
    perunit --> io[perunit-io]
    batch --> compile[perunit-compile]
    batch --> solve[perunit-solve]
    control --> compile
    control --> solve
    io --> model[perunit-model]
    compile --> model
    compile --> numeric[perunit-numeric]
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
| `v_start` | start voltages. They also carry the setpoints: the full value at reference buses, the magnitude at PV buses |

A problem may contain several electrical islands as long as each has a
reference bus. Bus positions are positions in this problem, not pandapower
indices; the compile layer keeps the mapping.

This is version 1 of the contract, frozen by
[ADR-0005](adr/0005-numeric-contract-v1.md); what came after M1 (the
constant-current share of voltage-dependent loads as `i_sched`, the DC,
fast-decoupled and fault problems) entered by amending that record. A
distributed slack is not in it.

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
| Convergence test | infinity norm of the per-unit power mismatch, strict `<` | `pypower/newtonpf.py`, pandapower 3.5.6 |
| `tolerance_mva` | compared with the **per-unit** mismatch, not divided by the base power. With `sn_mva = 100` the default 1e-8 is 1e-6 MVA | same; [ADR-0003](adr/0003-conformance-strategy.md) |
| Default start vector | DC power-flow angles, 1.0 p.u. at PQ buses, setpoints at generator buses (`init="dc"` for Newton-Raphson) | `run_newton_raphson_pf.py` |
| Why not a flat start | `mv_oberrhein` has 110/20 kV transformers with a 150° vector-group shift; from 0° everywhere plain Newton diverges. The start vector has to carry phase shifts | `crates/perunit-solve/tests/reference_cases.rs` |
| Islands without a reference | should not reach the solver, and the kernel refuses them by name (`IslandWithoutReference`, `IsolatedBus`). Without that check a floating island whose start satisfies its equations looks converged | `crates/perunit-solve/src/newton.rs`, `python/tests/test_kernel.py` |
| Open line switches | pandapower inserts auxiliary buses (`mv_oberrhein`: 179 buses become 185 matrix rows) | `kernel.json` of that case |
| Voltage angles | degrees in tables, radians inside; `calculate_voltage_angles=True` (pandapower 3.x default) | `runpp` signature |

The element models were pinned down in M1 and M2, each with a conformance
test: the transformer's T equivalent and its tap changers, `df` and
`parallel`, shunts, `ext_grid` and `gen` at one bus, the merging of buses
by switches. Where perunit departs from pandapower on purpose is listed in
the [M2](reports/M2.md) and [M2S](reports/M2S.md) reports.

## Repository map

```
crates/            one crate per layer, plus the contract and the test kit
src/               the facade crate `perunit`
python/            Python package (pyo3 + maturin)
validation/        pandapower reference generator and the committed reference
benches/           criterion benches; Python comparison against other tools
examples/          runnable examples (from M1)
experiments/       time-boxed prototypes with a written conclusion each
docs/              this file, ROADMAP.md, adr/, reports/
xtask/             `cargo xtask check`; every CI job is one of its steps
```
