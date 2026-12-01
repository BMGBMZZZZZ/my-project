# perunit

**A power-system steady-state engine in Rust that reads pandapower networks.**
Power flow first; batch studies, failures that explain themselves and
gradients next.

English | [简体中文](README.zh-CN.md)

> **Status: pre-alpha, milestones M0 and M1 of 5 done, M2 reviewed and awaiting the project lead.**
> `perunit.runpp(net)` runs an AC power flow on a pandapower network and
> writes pandapower's result tables, for networks of switches, lines,
> two- and three-winding transformers, impedances, voltage-dependent loads,
> static generators, storages, motors, generators, external grids, DC lines,
> shunts and ward equivalents. It is checked against pandapower on every
> commit; in pandapower's readings 56 of the 57 networks of its library that
> were tried give pandapower's results, and the last is one neither
> solves. Reactive limits of generators can be enforced; `perunit.rundcpp`
> runs a DC power flow; the fast-decoupled method is an option. Nothing
> is published on crates.io or PyPI yet.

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
study, where lightsim2grid has classes that reuse work and perunit has nothing
yet. And from a few hundred buses up perunit's default build is **slower** than
lightsim2grid, by the linear solver: pure-Rust faer against KLU. An optional
KLU backend closes that gap at the price of a C toolchain and an LGPL
dependency. Host, versions, all seven cases and the commands are in the
[M0 report](docs/reports/M0.md).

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
  are being prototyped; the front-runners are diagnostics that say *why* a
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
python/        Python package (pyo3 + maturin)
validation/    pandapower reference generator and reference data
benches/       criterion benches and comparisons with other tools
experiments/   time-boxed prototypes, each with a written conclusion
docs/          ARCHITECTURE.md, ROADMAP.md, adr/, reports/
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
| M2 | Real networks: switches, islands, fast-decoupled and DC | work done, not yet reviewed ([report](docs/reports/M2.md)) |
| M3 | Batch engine: time series, N-1, scenarios | |
| M4 | Signature features | |
| M5 | Release: PyPI, docs site, tutorials | |

Details: [docs/ROADMAP.md](docs/ROADMAP.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). `cargo xtask check` has to pass.

## Licence

Licensed under either of [Apache License, Version 2.0](LICENSE-APACHE) or
[MIT license](LICENSE-MIT) at your option. Contributions are accepted under
the same terms.

The optional `klu` feature statically links KLU from SuiteSparse, which is
LGPL-2.1-or-later. It is off by default.
