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
| [diagnostics](diagnostics/README.md) | When a power flow fails or returns something wrong, can a tool name the table cell to blame, show the evidence and propose a fix it has tried, without burying healthy networks in findings? | Yes where the failure shows (first finding names the element in 349 of 358 such faults, against no exception message of `runpp` that does), six times in ten where the result looks normal, and with false alarms on unfamiliar networks that only an unseen test set revealed. Candidate for a signature feature; needs provenance from the compile layer. Side result: 7 of 24 MATPOWER cases in pandapower's library differ from the originals through the side of their tap changers. |
