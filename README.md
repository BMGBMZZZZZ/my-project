# perunit

**A power-system steady-state engine in Rust that reads pandapower networks.**
The kernel does two things: power flow and three-phase short circuit by
IEC 60909. On top of it sits a study layer in Python: batch scans of
scenarios against operating modes, control loops and pass/fail criteria.

English | [简体中文](README.zh-CN.md)

> **Status (2026-12-15): the kernel is frozen, the study layer is in use.**
> The kernel (the Rust crates and the Python package `perunit`) completed
> milestones M0 to M2 and M2S, was accepted on 2026-12-01 and gets no new
> features. Since 2026-12-07 a study layer, `perunit_study`, sits on top of
> it and is the kernel's first user ([the study layer](#the-study-layer-perunit_study)).
> `main` as it stood before that is the branch `archive/main-2026-12-07`.
> Pre-alpha; nothing is published on crates.io or PyPI.
>
> `perunit.runpp(net)` runs an AC power flow on a pandapower network and
> writes pandapower's result tables, for networks of switches, lines,
> two- and three-winding transformers, impedances, voltage-dependent loads,
> static generators, storages, motors, generators, external grids, DC lines,
> shunts and ward equivalents; reactive limits, a DC power flow and the
> fast-decoupled method are there. `perunit.calc_sc(net)` computes
> three-phase short-circuit currents by IEC 60909-0:2016. Both were checked
> against pandapower 3.5.6: in pandapower's readings 56 of the 57 networks
> of its library that were tried give its power-flow results (the last is
> one neither solves), and the short-circuit currents equal its on every
> network compared, some 700 of them random.

<!-- First-screen slots, to be filled when there is something true to show:
     demo recording (`pu.runpp(net)` on a pandapower network: possible since M1),
     benchmark chart (M3: the reproducible benchmark). -->

## What works today

```python
import pandapower.networks as pn
import perunit as pu

net = pn.case118()
pu.runpp(net)        # fills net.res_bus, net.res_line, ... as pandapower.runpp does
```

Two things perunit reads differently from pandapower by default, because
pandapower's reading is not the physical one: a negative `i0_percent` of a
transformer (a capacitance; pandapower drops the sign) and
voltage-dependent loads (each load its own shares; pandapower averages
per bus). case118 has such transformers, so the call above gives other
voltages than pandapower's, by up to 0.014 p.u. With
`negative_i0="pandapower", voltage_dependent_loads="pandapower"` every
column of every result table equals pandapower's on 56 of 57 networks of
its library, the largest difference being 8e-8
([M2 report](docs/reports/M2.md), which also lists where the two still
differ). What `runpp` does not model yet it refuses
by name instead of leaving out: `NetworkError: the network has elements that
perunit does not model yet: svc (1 row)`, `load[3].p_mw has no usable
value`, `line[5] has no series reactance, which a DC start divides by`.

Below that sits the solver kernel, at the level of pandapower's internal
`newtonpf`: you give it an admittance matrix, injections and bus types.

```python
import numpy as np
import pandapower as pp
import pandapower.networks as pn
import perunit as pu

net = pn.case118()
pp.runpp(net)                              # pandapower assembles Ybus and Sbus
k = net._ppc["internal"]

vm = np.abs(k["V"])                        # setpoints at reference and PV buses,
vm[k["pq"]] = 1.0                          # 1.0 p.u. everywhere else,
v0 = vm * np.exp(1j * np.angle(k["V"][k["ref"][0]]))   # all at the reference angle

res = pu.newton_pf(k["Ybus"], k["Sbus"], v0, k["ref"], k["pv"], k["pq"])
print(res.converged, res.iterations, abs(res.v - k["V"]).max())   # True 4 2.0e-10
```

The same from Rust, on one of the pandapower reference cases in this
repository:

```text
$ cargo run --release --example kernel -- case118
case118: 118 buses, 181 unknowns
  structure analysis      104.3 us
  Newton solve            316.4 us  (3 steps)
  mismatch per step   2.6e0 -> 1.3e-1 -> 3.3e-4 -> 5.8e-9 p.u.
  against pandapower  |dVm| <= 1.4e-10 p.u., |dVa| <= 2.4e-8 deg
  (reference: pandapower solved to 1e-10 p.u. in 4 steps; this run stops at 1e-8)
```

### How it compares, so far

One kernel call on identical inputs (what pandapower hands to its own kernel),
milliseconds, single thread:

| case | buses | pandapower 3.5.6 (numba) | lightsim2grid 1.3.1 (KLU) | perunit (pure Rust) |
|---|---:|---:|---:|---:|
| case30 | 30 | 2.585 | 0.114 | 0.082 |
| case118 | 118 | 3.392 | 0.335 | 0.355 |
| case300 | 300 | 6.709 | 0.924 | 1.655 |
| case1354pegase | 1 354 | 25.378 | 4.106 | 8.903 |

Read this carefully. It is a kernel, not `runpp`. It is one call, not a batch
study, where lightsim2grid has classes that reuse work and the kernel has
none (the batch loops of the study layer are Python, call `runpp` once per
case and reuse no factorization). And from a few hundred buses up perunit's default build is **slower** than
lightsim2grid, by the linear solver: pure-Rust faer against KLU. An optional
KLU backend closes that gap at the price of a C toolchain and an LGPL
dependency. Host, versions, all seven cases and the commands are in the
[M0 report](docs/reports/M0.md).

## The kernel: how it works and what is particular about it

### From tables to results

```text
pandapower tables     model            compile             contract            solve          result tables
(engineering units) ─► perunit-model ─► perunit-compile ─► PfProblem (p.u.) ─► perunit-solve ─► net.res_*
                                         │                                                     ▲
                                         └──────── Provenance: rows and branches ↔ elements ───┘
```

1. **Model**: element tables stored by column, with pandapower's column
   names, units and meanings ([ADR-0004](docs/adr/0004-model-data-layout.md)).
2. **Compile**: elements become numbers. Topology (buses joined by a closed
   bus switch are one row; an open line switch adds an auxiliary bus; what
   no line or transformer joins to a reference bus takes no part); element
   models in per unit (pi model of a line, T model of a transformer with
   ratio and phase-shifting tap changers and characteristic tables,
   three-winding transformers, ZIP loads, ...); the bus admittance matrix,
   the scheduled injections and the voltage setpoints. Alongside, the
   `Provenance`: which elements stand behind every row and branch of the
   numeric problem, and what was left out and why.
3. **The numeric contract** ([ADR-0005](docs/adr/0005-numeric-contract-v1.md)):
   the only data the compile layer and the solve layer share. Everything is
   in per unit of the system base `base_mva` and of each bus's nominal
   voltage. Whatever is linear in the voltage (shunts, line charging, the
   constant-impedance share of loads) is in the admittance matrix, the
   constant-current share is carried separately, constant power is the
   scheduled injection. Setpoints travel in the start vector and a solver
   must not move them.
4. **Solve**: sees a matrix, bus types and injections. It cannot name the
   type "transformer".

### Algorithms

| Calculation | Principle | In this implementation |
|---|---|---|
| Newton-Raphson power flow (`algorithm="nr"`) | Polar coordinates, power mismatch. Unknowns: angles of the non-reference buses, then magnitudes of the PQ buses. Equations: ΔP of the non-reference buses, then ΔQ of the PQ buses | Converged when the infinity norm of the per-unit mismatch is strictly below `tolerance_mva` (default 1e-8 p.u., which is 1e-6 MVA on a 100 MVA base). The default start takes its angles from a DC power flow and so carries transformer phase shifts (a distribution network with 150° vector groups diverges from a flat start) |
| Step control (`"nr_damped"`) | A Newton step that does not bring the mismatch down is halved until it does, down to 1/1024 | Takes the same steps as the plain iteration where that converges; where there is no solution it says not converged |
| Fast decoupled (`"fdxb"`, `"fdbx"`) | Angles follow active power, magnitudes follow reactive power, each through a matrix that stays constant | Two matrices factorized once, two triangular solves per step. The mismatch is the exact one, so it converges to the solution of the problem and not of an approximation; convergence is linear |
| Continuation in the load level (`init="continuation"`) | All injections scaled by a level from 0 to 1; each solution starts the next level | Arrives where a direct solve fails for want of a start; where there is no solution at full load it says how far there is one |
| DC power flow (`rundcpp`) | One linear solve for the angles | Also the start of the Newton iteration |
| Reactive limits (`enforce_q_lims=True`) | An outer loop: a voltage-controlled bus beyond a limit gives up its voltage and feeds in the limit; solve again from the voltages just found, until none is beyond | In the controller layer; the kernel still solves one power flow per call. A bus that gave up its voltage does not take it back, as in pandapower |
| Three-phase short circuit (`calc_sc`) | IEC 60909-0:2016, equivalent voltage source at the fault location: I″k = c·Un / (√3·\|Zkk + Zf\|), with Zkk the driving-point impedance, from Y·z = e_k | One factorization, one solve per fault location; complex systems are solved as real ones of twice the size, so every real LU backend serves. Peak current `ip` with κ by method B or C (equivalent frequency), thermal equivalent `Ith`; the correction factor K_T of network transformers; full-size converters as sources of k times their rated current (highest currents only) |

All linear algebra goes through one small trait, `SparseLu`
([ADR-0002](docs/adr/0002-linear-solver.md)): symbolic analysis once per
sparsity pattern, numeric factorization per matrix, solve in place, and a
transposed solve. The default backend is faer's simplicial (left-looking)
LU with an AMD ordering of A + Aᵀ; the optional KLU backend refactorizes
with the pivots it remembered.

### What is particular

Each row names its evidence and its limit. None of this is about speed.

| Property | How | Evidence | Limit |
|---|---|---|---|
| Compatibility is a tested contract | Compared with a committed pandapower 3.5.6 reference at three levels (admittance matrix, solver, result tables); thresholds 1e-6 p.u. and 1e-4° | 56 of 57 library networks equal in every column, largest difference 8e-8; short circuit equal on some 700 random networks ([M2](docs/reports/M2.md), [M2S](docs/reports/M2S.md)) | It shows "equal to pandapower", not "conforms to the standard": seven places of the short-circuit calculation are doubted |
| Nothing is left out silently | An element that is not modelled and would change the result, or a missing value, is an error that names table and row | tests of `NetworkError`; [ADR-0005](docs/adr/0005-numeric-contract-v1.md): a solver is never handed less than the network it was asked for | Covers the columns pandapower's power flow and short circuit read |
| Differences from pandapower are written down and switchable | Two readings differ by default (negative `i0_percent`, voltage-dependent loads) and an argument switches each back; the short-circuit differences are listed in the report | the lists in the M2 and M2S reports | Default results therefore differ from pandapower's on some networks (case118: up to 0.014 p.u.) |
| Layers the compiler enforces | The compile and solve layers share the contract crate and nothing else | the crate graph ([ADR-0001](docs/adr/0001-layered-architecture.md)) | – |
| Structure is analysed once | Unknown numbering, the Jacobian's pattern, its symbolic analysis and all work arrays are made when a solver is built; an iteration refills values in place. A solver serves any problem with the same bus types and admittance pattern | a repeated solve allocates nothing, checked by `crates/perunit-solve/tests/allocations.rs` | Checked for the pure-Rust backend only; the iteration with step control allocates; the Rust batch layer that would use this (M3) does not exist |
| "No solution" is told apart from "looks converged" | Before every solve each island is checked for a reference bus and named if it has none | without the check a floating island whose start satisfies its equations passes for converged | – |
| Results lead back to elements | `Provenance` records the elements behind every row and branch | the result tables are written through it | Diagnostics (M4) exist as a prototype only |
| Element models written once, over any number type | A model is a function over a trait `Real`: on `f64` it gives admittances, on dual numbers their derivatives with respect to the parameters, from the same formulas ([ADR-0006](docs/adr/0006-generic-element-models.md)) | a test per model compares the dual-number derivatives with central differences | Sensitivities from result tables back to element tables are not a feature; the transposed solve of `SparseLu` is there for adjoints and has no user yet |
| Pure-Rust default build, permissive licences | No system libraries; the kernel compiles to WebAssembly | a 38 kB gzipped module with no imports, run in Node and Chromium | Slower than KLU, see below |

On maturity: Newton's method, the fast-decoupled method, continuation and
the equivalent voltage source of IEC 60909 are established algorithms, and
nothing here is new as an algorithm. What is particular is the combination
of the properties above. Differentiable models and diagnostics that explain
a failure are exploration, with prototypes in `experiments/`.

**Where it is behind**, as plainly: from a few hundred buses up one solve
of the default build takes about twice as long as lightsim2grid with KLU
(case1354pegase above: 8.9 ms against 4.1 ms), by the linear solver; there
is no batch layer in Rust and no interface that reuses factorizations
across solves; there is no zero-sequence system, hence no unbalanced faults
and no unbalanced power flow.

## The study layer (`perunit_study`)

`python/perunit_study/` is a second Python package on top of the kernel,
shipped in the same wheel (extra `perunit[study]`). It imports `perunit`;
`perunit` does not import it. It was written for one study, the comparison
of station layouts of a microgrid, and its input format and control rules
are that study's: **it is not a general tool.** What follows is what it
adds to the kernel.

| What | How |
|---|---|
| A generic structure of rows, columns and a judge | For instance scenarios (operating section × grid availability × contingency) against operating modes (combinations of bus ties and the state of the point of common coupling); a cell says pass or fail, the binding criterion and the margin |
| A solve with explicit state | `network + input state → result + output state`; the state is tap positions, capacitor steps and switch positions. The kernel keeps no state between calls |
| Automatic actions after a contingency | Breakers at a faulted bus trip, islands are found, earthing-transformer breakers follow an interlock rule |
| Control loops | On-load tap changers, capacitor switching, storage converters that hold a bus voltage off grid and feed reactive power when grid connected. All are loops around the kernel's power flow |
| Droop power flow off grid | An island has no balancing node and the frequency is an unknown; grid-forming sources share active power by P = P0 − (Pn/R)·(f − fn)/fn, a source at a limit stays there. The network is taken at rated frequency |
| Short-circuit scans | Highest and lowest I″k and `ip` over mode × network after the contingency (IEC 60909-0:2016). Converter contributions of k times rated current are added as magnitudes, an upper bound of the phasor sum |
| Motor starting | By the equivalent impedance: the starting motor becomes its locked-rotor impedance, taps and capacitors stay where they were, one more solve; bus voltages and converter currents are held against limits |
| Static voltage stability margin | Bisection on a load factor, with the kernel's continuation |
| Criteria and configuration | Every limit and assumed value is in one file; a missing key is an error, not a default. Every result carries the hashes of its inputs and a copy of the configuration |
| Decision | A minimum cover of operating modes on the matrix, a ranking in several levels |
| Sensitivity | One assumption changed at a time, in three depths: judge again, repeat the short-circuit scan, solve again |
| Reuse of stored results | No new solves: envelopes per bay, attribution of failures, a pre-screen of overcurrent protection (lowest fault current over highest load current), a graph of mode transitions, annual losses |
| Cross-check with another solver | The same controls, criteria and scan with pandapower as the solver, compared cell by cell |
| Handover to PowerFactory | Build tables and reference results written out after five self-checks; PowerFactory exports put beside the engine's results. Data only: no tolerance, no verdict |

Declared and refused by name: sequence networks and unbalanced faults, an
iteration with converters as current sources, time series. The short
circuit of an island fed by converters alone is something the kernel cannot
compute; the study layer leaves it unevaluated and records it.

## Where it stands

| | |
|---|---|
| Kernel: works, compared with pandapower | AC power flow (Newton, step control, fast-decoupled, continuation), reactive limits, DC power flow; three-phase short-circuit currents `I"k`, `ip`, `Ith` at buses and in branches; a reader for MATPOWER case files |
| Study layer: works (Python, on top of the kernel) | batch scans of scenarios against operating modes, control loops (tap changers, capacitors), droop power flow off grid, short-circuit scans, motor starting, static voltage stability margin, sensitivities, a cross-check with another solver, data handover to PowerFactory ([the study layer](#the-study-layer-perunit_study)) |
| Reports | [M0](docs/reports/M0.md), [M1](docs/reports/M1.md), [M2](docs/reports/M2.md), [M2S](docs/reports/M2S.md): what was built, how it was checked, what an independent review found, where it differs from pandapower and why |
| Not there | unbalanced faults (no zero-sequence data); power station units; the breaking current `Ib` and the steady-state current `Ik`; unbalanced power flow; controllers inside the kernel (tap changers that regulate, Volt-VAR; the study layer has them as outer loops, which is not the kernel); FACTS and DC buses; time series; state estimation, OPF |
| Planned and not started | the batch engine in Rust (M3; batch loops are written in Python in the study layer, one solve takes about 5 ms and that has been enough), explainable diagnostics and sensitivities (M4, [ADR-0007](docs/adr/0007-signature-features.md), with prototypes in `experiments/`), a release (M5) |
| Open questions | seven places in the short-circuit calculation where perunit does what pandapower does and it is doubted that the standard says so ([M2S report](docs/reports/M2S.md#open-against-the-standard)) |

It is not a tool for work that has to be signed: use PowerFactory, ETAP or
pandapower for that. What it suits is comparing options and pre-screening,
where many runs are needed and a commercial program checks the conclusion
afterwards. What it is: a power-flow and short-circuit
kernel in Rust whose results have been compared with pandapower's column
by column, with the differences written down.

## Why

There are fast power-flow kernels already, in C++ and in Rust. Speed alone is
not the reason for this project. What it commits to:

- **pandapower compatibility as a tested contract.** Every result is compared
  with pandapower, at three levels (admittance matrix, solver, result tables),
  against a committed reference: 1e-6 p.u. and 1e-4 degree are the thresholds,
  the kernel is at 5e-10 today. See
  [ADR-0003](docs/adr/0003-conformance-strategy.md).
- **A pure-Rust default build** with permissive licences: no system
  libraries, and it runs in a browser (the kernel is a 38 kB gzipped
  WebAssembly module with no imports). See
  [ADR-0002](docs/adr/0002-linear-solver.md).
- **Layers the compiler enforces.** Solvers work on numbers and cannot name a
  component type. See [ADR-0001](docs/adr/0001-layered-architecture.md).
- **Depth in one or two places where open-source tools are thin.** Candidates
  were prototyped and not taken further; the front-runners were diagnostics that say *why* a
  power flow failed and gradients through full pandapower models. See the
  [roadmap](docs/ROADMAP.md#exploration-line).

What it is not, today: a replacement for pandapower, lightsim2grid, Power Grid
Model or RustPower. Use those.

## Try it from source

```bash
git clone https://github.com/BMGBMZZZZZ/my-project perunit && cd perunit
cargo xtask check                                   # format, lints, tests, docs, wasm build
cargo run --release --example kernel -- case300     # solve a reference case
```

Python, in a virtualenv with the packages of `validation/requirements.lock`
(builds the wheel, installs it and runs its tests against pandapower):

```bash
cargo xtask python
```

Rust 1.88 or newer; the repository pins the toolchain it is developed with.

## Layout

```
crates/        one crate per layer: model, io, compile, numeric (the contract), solve, batch, control
python/        Python packages (pyo3 + maturin): the kernel binding perunit, the study layer perunit_study
validation/    pandapower reference generator and reference data
benches/       criterion benches and comparisons with other tools
experiments/   time-boxed prototypes, each with a written conclusion
docs/          ARCHITECTURE.md, ROADMAP.md, adr/, reports/, study/ (framework, assumptions and results of the study layer)
```

Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (diagrams render on
GitHub) and the
[whiteboard](https://claude.ai/artifact/LWUps1FaETSyG2tqoqXkb2) (may require a
login).

## Roadmap

| | Milestone | Status |
|---|---|---|
| M0 | Foundation: repository, CI, conformance and benchmark framework | done ([report](docs/reports/M0.md)) |
| M1 | Trustworthy power flow: pandapower JSON in, results that match pandapower | done ([report](docs/reports/M1.md)) |
| M2 | Real networks: switches, islands, fast-decoupled and DC | done ([report](docs/reports/M2.md)) |
| M2S | Three-phase short-circuit currents, IEC 60909-0:2016 | done ([report](docs/reports/M2S.md)) |
| M3 | Batch engine: time series, N-1, scenarios | not started; the kernel is frozen, batch loops are in the study layer, in Python |
| – | Study layer `perunit_study` ([ADR-0009](docs/adr/0009-study-layer.md)) | delivered; not a kernel milestone |
| M4 | Signature features: diagnostics, sensitivities | not started |
| M5 | Release: PyPI, docs site, tutorials | not started |

Details: [docs/ROADMAP.md](docs/ROADMAP.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). `cargo xtask check` has to pass.

## Licence

Licensed under either of [Apache License, Version 2.0](LICENSE-APACHE) or
[MIT license](LICENSE-MIT) at your option. Contributions are accepted under
the same terms.

The optional `klu` feature statically links KLU from SuiteSparse, which is
LGPL-2.1-or-later. It is off by default.
