# Experiments

Time-boxed prototypes that answer one question each. An experiment has a
write-up with the question, the method, the numbers and a conclusion, and the
code to reproduce it. Experiments are allowed to be rough; they are not allowed
to be vague about what they found.

Rules (from the roadmap's exploration line):

- at most one week per direction;
- a conclusion is mandatory, and "this does not work" is a valid one;
- an experiment that becomes a feature moves out of this directory through an
  ADR.

| Experiment | Question | Conclusion |
|---|---|---|
| [faer-sparse-lu](faer-sparse-lu/README.md) | Is a pure-Rust sparse LU fast enough to be the default linear solver? | Yes as a default, with a known gap: correct everywhere, on par with KLU for a pivoting factorization, 2 to 4 times behind in a Newton loop because it has no refactorization path. Fed [ADR-0002](../docs/adr/0002-linear-solver.md). |
| [wasm-smoke](wasm-smoke/README.md) | Does the solver kernel compile to `wasm32-unknown-unknown`, and does it actually run in a browser? | Yes: 102 kB, no imports, all reference cases agree with pandapower in Node and Chromium at 1.2 to 1.7 times the native time. |
