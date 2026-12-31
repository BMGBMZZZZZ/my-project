# ADR-0002: Linear solver: pure-Rust default, KLU optional

- Status: Accepted
- Date: 2026-11-29
- Deciders: project lead (default pure Rust, KLU optional: project brief rule 4), core developer (trait shape, faer configuration)

## Context

A Newton-Raphson power flow spends most of its time factorizing one sparse
matrix per iteration. All of these matrices share a sparsity pattern, within a
solve and, in batch studies, across thousands of solves.

The project brief asks for a linear-solver trait with a pure-Rust default and
KLU (LGPL) as an optional feature. What it leaves open:

1. What must the trait look like so that the roadmap fits behind it: reuse of
   the symbolic analysis (batch layer), transposed solves (adjoint
   sensitivities), no allocation per iteration, WebAssembly?
2. Is a pure-Rust sparse LU fast enough on power-flow Jacobians to be the
   default, and how should it be configured?
3. What exactly does the KLU option cost in licence and build terms?

## Options

| | Option | For | Against |
|---|---|---|---|
| A | faer 0.24 sparse LU, its general pipeline (COLAMD ordering; supernodal or simplicial chosen by faer) | pure Rust, MIT, one function call | measured slower than B on these matrices; internal factors not inspectable |
| B | faer's simplicial (left-looking, Gilbert-Peierls) LU with an AMD ordering of `A + Aᵀ`, assembled from faer's public building blocks | pure Rust, MIT; fastest pure-Rust configuration measured; factors accessible (fill, pivots) | plain partial pivoting on every factorization; no cheap refactorization |
| C | KLU through FFI as the default | fastest measured; refactorization with remembered pivots | C toolchain required; LGPL-2.1-or-later linked statically; no `wasm32-unknown-unknown` without a C-to-wasm toolchain |
| D | A Rust translation of KLU | KLU's algorithm without the C toolchain | a translation is a derivative work and carries KLU's licence. gridoxide, which ships one, states that its default build is therefore `Apache-2.0 AND BSD-3-Clause AND LGPL-2.1-or-later`. Ruled out by brief rules 4 and 5 |
| E | Other pure-Rust crates: `rsparse` 1.2.1 (declared MIT, follows CSparse), `rlu` 0.7.0 (BSD-3-Clause, Gilbert-Peierls) | pure Rust | **not measured in M0**. `rsparse`'s CSparse lineage would need a provenance review first, because CSparse is distributed under the LGPL |
| F | Our own left-looking LU with KLU-style refactorization, written from the literature | the missing fast path, under our licence | real work; only justified once measurements say the gap matters |

## Decision

1. **Trait.** `perunit_solve::linear::SparseLu`:

   ```rust
   pub trait SparseLu: Sized {
       const NAME: &'static str;
       fn analyze(pattern: Pattern<'_>) -> Result<Self, LinearError>;          // once per pattern
       fn factorize(&mut self, values: &[f64]) -> Result<(), LinearError>;     // per matrix
       fn solve_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError>;
       fn solve_transpose_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError>;
       fn factor_nnz(&self) -> Option<usize> { None }
   }
   ```

   Singular matrices are an error value, never NaNs in the solution. Every
   backend passes the same conformance suite (`linear::testing::conformance`).

2. **Default backend: option B** as `FaerLu` (feature `faer`, on by default).

3. **Optional backend: KLU** as `KluLu` (feature `klu`, off by default),
   through the raw bindings of `klu_sys` 0.2.0. First factorization pivots;
   later ones use `klu_refactor` and fall back to fresh pivoting if a
   remembered pivot is zero.

4. **Follow-up, scheduled for M3:** give the pure-Rust path a numeric-only
   refactorization that reuses the pivot sequence and the pattern of `L` and
   `U` from the last pivoting factorization (option F, narrowed to that one
   capability). The measurements below bound what it can gain.

## Evidence

Host: Intel Xeon @ 2.10 GHz (Sapphire Rapids, 4 vCPUs, KVM guest), Linux 6.18,
rustc 1.97.0, faer 0.24.4, KLU 1.3.9 as vendored by `klu_sys` 0.2.0. Single
thread, fastest of 30 batches. The machine is a shared VM; repeated runs moved
individual numbers by up to about 20 %. Reproduce with

```text
cargo run --release --example exp-faer-sparse-lu --features klu
```

**Factorizing the Newton Jacobian at the solution** (microseconds):

| case | dim | nnz(J) | A: faer COLAMD | B: faer AMD | KLU factor | KLU refactor | fill B | fill KLU |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| case9 | 14 | 82 | 1.8 | 1.8 | 1.9 | 0.5 | 1.56 | 1.46 |
| case14 | 22 | 146 | 4.0 | 2.6 | 2.8 | 0.7 | 1.26 | 1.26 |
| case30 | 53 | 361 | 10.2 | 7.7 | 7.0 | 2.4 | 1.44 | 1.37 |
| case118 | 181 | 1 051 | 31.3 | 22.8 | 19.2 | 5.5 | 1.51 | 1.46 |
| case300 | 530 | 3 736 | 328.4 | 221.7 | 181.0 | 28.0 | 1.79 | 1.63 |
| case1354pegase | 2 447 | 15 803 | 1 508.1 | 1 153.1 | 849.2 | 234.2 | 1.87 | 1.55 |
| mv_oberrhein | 366 | 2 180 | 43.7 | 46.2 | 32.2 | 10.8 | 1.41 | 1.17 |

`fill` is nnz(L+U) / nnz(J). KLU's count leaves out entries in off-diagonal
blocks of its block triangular form.

- B is faster than A on five of seven cases, by up to 1.5 times. case9 is a
  tie, and on `mv_oberrhein` A is 5 % ahead, which is inside the noise.
- Without a fill-reducing ordering the same factorization of case1354pegase
  takes 1.37 **seconds** with a fill of 130. The ordering is not optional.
- B is between 0.9 and 1.4 times KLU's pivoting factorization.
- KLU's refactorization is 2.9 to 6.5 times faster than its own pivoting
  factorization. That ratio, not the 0.9 to 1.4 above, is the gap that matters
  inside a Newton loop, and it is what decision 4 goes after.
- Symbolic analysis (B: 826 µs, KLU: 856 µs on case1354pegase) and a single
  solve (B: 32 µs, KLU: 27 µs) are on par.

**The whole Newton kernel**, pandapower's start vector, tolerance 1e-8 p.u.
(microseconds; `cold` includes building the solver, `warm` reuses it):

| case | buses | steps | faer cold | faer warm | KLU cold | KLU warm | warm ratio |
|---|---:|---:|---:|---:|---:|---:|---:|
| case9 | 9 | 3 | 12.8 | 8.0 | 10.0 | 3.8 | 2.1 |
| case14 | 14 | 3 | 18.5 | 12.4 | 15.3 | 6.3 | 2.0 |
| case30 | 30 | 3 | 44.4 | 32.3 | 35.3 | 16.1 | 2.0 |
| case118 | 118 | 3 | 252.9 | 105.5 | 186.7 | 50.3 | 2.1 |
| case300 | 300 | 4 | 1 581.3 | 1 252.0 | 860.3 | 305.4 | 4.1 |
| case1354pegase | 1 354 | 5 | 8 432.2 | 7 278.2 | 4 295.6 | 2 537.3 | 2.9 |
| mv_oberrhein | 185 | 4 | 426.5 | 287.8 | 230.7 | 124.3 | 2.3 |

Both backends reproduce pandapower's voltages to within 4.8e-10 p.u. and
4.5e-8 degree on every case.

**Against existing kernels**, one cold call each on identical inputs
(`python benches/python/kernel_compare.py`; pandapower 3.5.6 with numba 0.68.1,
lightsim2grid 1.3.1, same host, milliseconds):

| case | buses | pandapower kernel | lightsim2grid kernel | perunit (faer) |
|---|---:|---:|---:|---:|
| case9 | 9 | 2.278 | 0.088 | 0.045 |
| case14 | 14 | 2.455 | 0.092 | 0.052 |
| case30 | 30 | 2.585 | 0.114 | 0.082 |
| case118 | 118 | 3.392 | 0.335 | 0.355 |
| case300 | 300 | 6.709 | 0.924 | 1.655 |
| case1354pegase | 1 354 | 25.378 | 4.106 | 8.903 |
| mv_oberrhein | 185 | 4.261 | 0.367 | 0.574 |

This is a kernel call, not `runpp` end to end, and not a batch study, where
lightsim2grid reuses work across solves and perunit has nothing yet. Read as:
the pure-Rust default is ahead of lightsim2grid's kernel below roughly 100
buses, level at 118, and 1.6 to 2.2 times behind from 185 buses up. It is 3
to 50 times ahead of pandapower's own kernel.

**WebAssembly.** The kernel with the faer backend compiles to
`wasm32-unknown-unknown` (102 kB, 38 kB gzipped, no imports) and solves all
seven cases in Node 22 and Chromium 158 at 1.2 to 1.7 times the native warm
time (`experiments/wasm-smoke`). KLU was not tried on that target.

## Consequences

- The default build has no system dependencies, permissive licences only, and
  runs in a browser. It pays for that with a factor of 2 to 4 in a warm Newton
  solve against KLU on the cases measured.
- Anyone who needs the speed today builds with `--features klu`. That feature:
  - needs a C compiler;
  - statically links KLU, BTF (LGPL-2.1-or-later) and AMD, COLAMD
    (BSD-3-Clause). Binaries that include it, wheels in particular, have to
    meet the LGPL's relinking terms. **No binary with this feature is
    published before the project lead has decided how** (M5);
  - hides its copyleft part from licence scanners: `klu_sys` declares
    `Apache-2.0`, which describes the bindings only;
  - ships KLU 1.3.9 from 2018;
  - does not build on Windows, on purpose: `klu_sys` declares `size_t` as C
    `unsigned long`, which is 32 bits on 64-bit Windows, so its settings
    struct is shorter than the one KLU writes to. The crate refuses to
    compile with the feature there. CI builds and tests it on Linux and
    macOS.
- `FaerLu` pivots by magnitude on every factorization. That is robust, with no
  stale pivot order to worry about, but it ignores the structural symmetry the
  AMD ordering assumed and produces 0 to 21 % more fill than KLU here.
- faer does not report a zero pivot; `FaerLu` scans the pivots after each
  factorization and returns `LinearError::Singular`. The same scan yields the
  pivot range, a cheap conditioning indicator that diagnostics can use.
- **The matrices of a fault are factorized with fresh and full pivoting
  whatever the backend** (`SparseLu::factorize_afresh`, 2026-12-30). KLU stays
  on the diagonal down to a thousandth of the largest entry of a column, and
  with the pivots of the matrix before. That suits the Jacobians of an
  iteration. A network of reactances has next to nothing on the diagonal of its
  real matrix, and at another frequency it is another matrix: beside joints of
  next to no impedance single results with KLU were off by up to 4 % where the
  default backend is right within 0.04 %. They now agree.
- **A backend can tell its pivots**, where in the matrix they are and which
  sign they have (`SparseLu::pivots`, 2026-12-31). The sign of the determinant
  of a Jacobian follows from them, and with it whether a solution of a power
  flow lies beyond a limit of the network
  ([M2.md](../reports/M2.md#warnings-that-pandapower-does-not-give)). Without
  them nothing is said of it. `klu_sys` leaves the objects of KLU opaque and
  does not build `klu_extract`, so `KluLu` reads them where klu.h says that they
  are.
- The trait is expected to grow in M3: a symbolic analysis shared across
  threads, several right-hand sides, and the refactorization of decision 4.
  Option E gets measured in the same round.
- Revisit this ADR if decision 4 does not bring the pure-Rust warm solve to
  within about 1.5 times KLU.
