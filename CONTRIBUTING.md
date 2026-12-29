# Contributing

## The one command

```bash
cargo xtask check
```

runs formatting, lints (warnings are errors), all tests including the
conformance tests against pandapower, the documentation build and the
WebAssembly build. It needs nothing but rustup; the toolchain is pinned in
`rust-toolchain.toml` and installs itself.

```bash
cargo xtask check --all        # adds every step below that needs other tools
cargo xtask test clippy        # any subset of steps, in the order given
cargo xtask bench              # feasibility tables and criterion benches into benches/results/
```

Every CI job is one of these steps, so a check has one definition: what
passes here passes there.

| Step | What it does | Needs |
|---|---|---|
| `fmt`, `clippy`, `test`, `doc`, `wasm` | the core gate | the Rust toolchain |
| `klu` | lints and tests the other feature sets: both backends, KLU alone, no backend | a C compiler; not on Windows |
| `wasm-run` | runs the wasm kernel in Node against the reference | Node 18 or newer |
| `python` | builds the wheel, installs that file, tests it | an active virtualenv, see below |
| `reference` | regenerates the pandapower reference, fails on drift | the same virtualenv |
| `deny` | dependency licences of the whole workspace | `cargo install cargo-deny` |
| `msrv` | builds everything with the minimum supported Rust | `rustup toolchain install 1.88.0` |

The virtualenv, with every package pinned:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r validation/requirements.lock
```

## Ground rules

These come from the project brief. Changing one takes an ADR and the project
lead's sign-off.

1. **Layer boundaries are fixed.** A crate may only depend on the crates
   listed for it in [ADR-0001](docs/adr/0001-layered-architecture.md). In
   particular `perunit-solve` depends on `perunit-numeric` and nothing else of
   ours.
2. **Correctness before speed.** Anything that computes a result needs a
   conformance test against pandapower (1e-6 p.u., 1e-4 degree). Optimise
   afterwards, with a benchmark that shows the gain.
3. **pandapower compatibility.** Same inputs, same conventions, same results,
   but where pandapower's result is not the physical one or not the standard's.
   Such a difference is numbered in a report with the size of its effect and
   has a test, and where it concerns a whole class of networks an option
   reproduces pandapower
   ([ADR-0003, amendment](docs/adr/0003-conformance-strategy.md#amendment-2026-12-29)).
4. **The default build is pure Rust and permissively licensed.** Dependencies
   with other licences, or that need a C toolchain, go behind an opt-in
   feature and into an ADR. `cargo xtask deny` has to pass.
5. **Ideas, not code, from other projects.** pandapower is BSD-3-Clause;
   lightsim2grid, Power Grid Model and RustPower are MPL-2.0; SuiteSparse KLU
   is LGPL. Read their papers and docs, compare against their output, do not
   port or translate their source. If porting something is truly necessary,
   raise it first.
6. **No overclaiming.** No "first" or "fastest" without a search or a
   benchmark behind it. Benchmarks state hardware, versions and the command
   to reproduce them, and include the cases where we are slower.

## The study layer

`python/perunit_study/` is a package of its own on top of the kernel
([ADR-0009](docs/adr/0009-study-layer.md)); what it computes and how to run
it is in [`docs/study/`](docs/study/README.md). Its tests are in
`python/tests/study/` and run with `cargo xtask python`. Those that need the
published TR4 inputs read two checkouts named by `PERUNIT_STUDY_CASES` and
`PERUNIT_STUDY_SECTIONS` and are skipped without them; CI sets both.

## Working on the code

- Code, comments and commit messages are in English.
- Commits are small and follow
  [Conventional Commits](https://www.conventionalcommits.org/):
  `feat(solve): ...`, `fix(compile): ...`, `docs: ...`, `test: ...`,
  `bench: ...`, `chore: ...`. The scope is the layer or directory.
- A decision that would be expensive to reverse gets an ADR in `docs/adr/`.
- A prototype goes into `experiments/` and ends with a written conclusion,
  whatever the outcome.
- `unsafe` is denied workspace-wide. The KLU backend and the wasm probe are
  the two FFI boundaries that opt out, each with a safety comment per block.

## Changing the reference data

`validation/reference/` is generated. Never edit it by hand.

```bash
python validation/generate_reference.py            # regenerate
python validation/generate_reference.py --check    # what CI runs
```

A new pandapower version or a new case is a commit of its own: the pins in
`validation/requirements.txt`, the refreshed `requirements.lock`, the script
and the regenerated files together, with the reason in the message.

## Licence of contributions

By contributing you agree that your contribution is licensed under
`MIT OR Apache-2.0`, like the rest of the project, without additional terms.
