# Contributing

## The one command

```bash
cargo xtask check
```

runs formatting, lints (warnings are errors), all tests including the
conformance tests against pandapower, the documentation build and the
WebAssembly build. It needs nothing but rustup; the toolchain is pinned in
`rust-toolchain.toml` and installs itself. CI runs the same steps, so if it
passes for you it passes there.

```bash
cargo xtask check --all        # adds: klu, wasm-run, python, reference
cargo xtask test clippy        # any subset of steps, in the order given
cargo xtask bench              # feasibility tables and criterion benches into benches/results/
```

| Step | Needs |
|---|---|
| `fmt`, `clippy`, `test`, `doc`, `wasm` | the Rust toolchain |
| `klu` | a C compiler |
| `wasm-run` | Node 18 or newer |
| `python` | an active virtualenv with `maturin` and `pytest` |
| `reference` | the same virtualenv with `pip install -r validation/requirements.txt` |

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
3. **pandapower compatibility.** Same inputs, same conventions, same results.
   Where pandapower's behaviour is surprising, match it and document it in
   `docs/ARCHITECTURE.md`.
4. **The default build is pure Rust and permissively licensed.** Dependencies
   with other licences, or that need a C toolchain, go behind an opt-in
   feature and into an ADR. `cargo deny check licenses` has to pass.
5. **Ideas, not code, from other projects.** pandapower is BSD-3-Clause;
   lightsim2grid, Power Grid Model and RustPower are MPL-2.0; SuiteSparse KLU
   is LGPL. Read their papers and docs, compare against their output, do not
   port or translate their source. If porting something is truly necessary,
   raise it first.
6. **No overclaiming.** No "first" or "fastest" without a search or a
   benchmark behind it. Benchmarks state hardware, versions and the command
   to reproduce them, and include the cases where we are slower.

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
pip install -r validation/requirements.txt
python validation/generate_reference.py            # regenerate
python validation/generate_reference.py --check    # what CI runs
```

A new pandapower version or a new case is a commit of its own: pins, script
and regenerated files together, with the reason in the message.

## Licence of contributions

By contributing you agree that your contribution is licensed under
`MIT OR Apache-2.0`, like the rest of the project, without additional terms.
