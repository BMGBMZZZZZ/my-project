# Experiment: faer sparse LU on power-flow Jacobians

- Date: 2026-11-29
- Status: concluded; result recorded in [ADR-0002](../../docs/adr/0002-linear-solver.md)

## Question

The project brief wants a pure-Rust default linear solver, "for example faer".
Is faer's sparse LU fast enough on the matrices a power flow produces, and in
which configuration?

## Method

For each of the seven pandapower reference cases
(`validation/reference/`), build the Newton Jacobian at the solution and
measure, single-threaded:

- symbolic analysis, numeric factorization, one solve, fill-in;
- for three faer configurations: AMD ordering of `A + Aᵀ` with the simplicial
  factorization (what the library ships as `FaerLu`), faer's general pipeline
  (COLAMD ordering, supernodal or simplicial as faer decides), and no ordering
  at all;
- for KLU 1.3.9 through the optional `klu` feature: its pivoting factorization
  and its refactorization with a remembered pivot order.

Then run the whole Newton kernel with either backend from pandapower's start
vector, once including the construction of the solver (`cold`) and once with
an existing solver (`warm`), and check the voltages against pandapower.

Timing is the fastest of 30 batches; the minimum rather than the median
because the host is a shared VM.

```text
cargo run --release --example exp-faer-sparse-lu --features klu
cargo bench --features klu --bench sparse_lu --bench newton     # criterion, for tracking
```

## Results

The full tables, with host and versions, are in
[ADR-0002](../../docs/adr/0002-linear-solver.md#evidence). In short, on
case1354pegase (Jacobian of dimension 2 447 with 15 803 entries):

| | analyze | factorize | solve | fill |
|---|---:|---:|---:|---:|
| faer, AMD + simplicial | 826 µs | 1 153 µs | 32 µs | 1.87 |
| faer, general pipeline | 1 970 µs | 1 508 µs | 32 µs | n/a |
| faer, no ordering | 71 µs | 1.37 s | 1 586 µs | 130 |
| KLU, pivoting | 856 µs | 849 µs | 27 µs | 1.55 |
| KLU, refactorization | | 234 µs | | |

Newton kernel, warm, same case: 7.3 ms with faer, 2.5 ms with KLU.

## Conclusion

1. **Correct.** Every configuration solves every case; residuals are at
   round-off level and the Newton results match pandapower to 4.8e-10 p.u.
2. **Ordering decides everything.** Without one the largest case is three
   orders of magnitude slower. AMD on `A + Aᵀ` with the simplicial
   factorization beats faer's general pipeline on these matrices, which have a
   symmetric pattern and almost no dense substructure for a supernodal method
   to exploit.
3. **On par with KLU where both pivot** (0.9 to 1.4 times KLU's time), **behind
   in a Newton loop** (2 to 4 times), because KLU refactorizes with a
   remembered pivot order and faer has no such path.
4. **Good enough for a default**, given what the default buys (no system
   dependencies, permissive licence, WebAssembly). Not good enough to stop
   there: the refactorization gap is the first thing to close in M3.

## Not covered

- Matrices beyond 2 447 unknowns. pandapower ships cases up to 9 241 buses;
  those join the reference set in M2 and this experiment should be rerun then.
- `rsparse` and `rlu`, the other pure-Rust candidates.
- Multi-threaded factorization. Power-flow matrices of this size do not
  benefit; batch studies parallelise across problems instead.
- A machine without noisy neighbours. Numbers moved by up to about 20 %
  between runs.
