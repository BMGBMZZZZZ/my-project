# ADR-0001: Layered architecture and crate boundaries

- Status: Accepted
- Date: 2026-11-29
- Deciders: project lead (layering, in the project brief), core developer (crate mapping)

## Context

The project brief fixes six logical layers and one rule about them:

1. API: Python first, WebAssembly optional; file formats.
2. Model: component data.
3. Compile: topology, bus merging, islands, admittance matrix; produces flat,
   contiguous numeric structures.
4. Solve: Newton-Raphson, fast-decoupled, DC; linear solver behind a trait.
5. Batch: time series, N-1, scenarios.
6. Controller: tap changers, reactive limits.

Batch and controller are orchestration: they call compile and solve. **The
solve layer only knows the numeric structures the compile layer produces; it
does not depend on component types.**

The brief leaves open how the layers map to code. That mapping decides whether
the rule is a convention people have to remember or something the compiler
checks.

## Options

**A. One crate, one module per layer.** Least ceremony. But Rust has no way to
forbid `solve` from importing `model` inside one crate, so the central rule
would rest on review discipline.

**B. One crate per layer, `solve` depending on `compile`** (the numeric types
live in `compile`). The rule is half enforced: `solve` would still depend on
`model` transitively and could name component types.

**C. One crate per layer, numeric types in `solve`** (`compile` depends on
`solve`). The solver cannot see components, but building an admittance matrix
would pull in the whole linear-algebra stack, and the dependency arrow points
against the data flow.

**D. One crate per layer plus a small contract crate** that holds only the
numeric structures. `compile` produces them, `solve` consumes them, neither
depends on the other.

## Decision

Option D.

| Crate | Layer | May depend on |
|---|---|---|
| `perunit-model` | model | nothing |
| `perunit-io` | API (file formats) | `model` |
| `perunit-numeric` | contract between compile and solve | nothing (except `num-complex`) |
| `perunit-compile` | compile | `model`, `numeric` |
| `perunit-solve` | solve | `numeric` |
| `perunit-control` | controller | `model`, `numeric`, `compile`, `solve` |
| `perunit-batch` | batch | everything above |
| `perunit` | facade | everything; re-exports the layers as modules |
| `perunit-py` (`python/`) | API (Python) | `perunit` |

Further points:

- The contract is a set of plain structures in per-unit (`PfProblem`:
  admittance matrix in CSC form, bus types, scheduled injections, start
  voltages). Its invariants are checked once at construction, so solvers do
  not re-validate. It is versioned as "v0" until M1 closes, because M1 will
  add voltage-dependent loads, reactive limits and distributed slack.
- Index semantics: positions in a `PfProblem` are compile-layer positions. The
  compile layer owns the maps back to component rows; this is what will let a
  diagnostic say `line[42]` instead of "row 317".
- Layers that are not implemented yet exist as crates with a documented
  contract and nothing else, so the dependency graph is already the final one.
- `cargo xtask check` is the single command behind the M0 acceptance
  criterion; CI runs the same steps.

## Evidence

- `cargo tree -p perunit-solve -e normal` lists `perunit-numeric`, `faer` and
  their dependencies; no `perunit-model`, no `perunit-compile`.
- The solver-level conformance tests
  (`crates/perunit-solve/tests/reference_cases.rs`) build their inputs from
  pandapower's numbers through the contract types alone and pass on all seven
  reference cases, which shows the contract is sufficient for a plain
  Newton-Raphson power flow.
- The kernel (`numeric` + `solve`) compiles to `wasm32-unknown-unknown` with
  an empty import list (`experiments/wasm-smoke`), which it could not do if it
  dragged file formats or Python types along.

## Consequences

- Eight crates to version and publish instead of one. They share one version
  number through the workspace until there is a reason to split.
- `perunit-numeric` is the stability hot spot. A change there touches compile,
  solve, batch and control at once, so changes go through an ADR once the
  contract leaves v0.
- Anything a solver needs from the network has to be expressible as numbers in
  the contract. That is deliberate friction: features such as reactive limits
  or tap control must be given a numeric formulation rather than a callback
  into component code.
- Whether the model layer uses struct-of-arrays tables or an entity-component
  store is left to an ADR at the start of M1; nothing here depends on it.
