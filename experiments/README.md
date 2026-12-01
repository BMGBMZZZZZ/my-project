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
| [diagnostics](diagnostics/README.md) | When a power flow fails or returns something wrong, can a tool name the table cell to blame, show the evidence and propose a fix it has tried, without burying healthy networks in findings? | Yes where the failure shows: the first finding names the changed row in 93 % of such faults, `pandapower.diagnostic` in 50 %, no exception message of `runpp` in any. Behind `pandapower.diagnostic` where the result looks normal (39 % against 51 %). Overall 74 % against 50 % on 424 distinct faults, after two earlier runs that said 85 % and were corrected by an unseen test set and an independent review. Candidate for a signature feature with the claim narrowed to failures that show; needs provenance from the compile layer. Side result: 7 of 24 MATPOWER cases in pandapower's library differ from the originals through the side of their tap changers. |
| [differentiable](differentiable/README.md) | Can perunit give exact derivatives of a power flow's results with respect to the columns of pandapower's tables, at about the cost of one more power flow, as a PyTorch and JAX operator? | Yes: 1 475 of 1 508 comparisons with a reliable finite difference of `pandapower.runpp` agree to 1e-4, all parameters agree with unrolled automatic differentiation to 2e-11; the gradient with respect to 17 199 parameters of a 1 354-bus network takes 22 ms. Three uses checked against pandapower (setpoints equal to its OPF, a tap position recovered from measurements, a ranking of what matters). The method is known; gradients down to pandapower's columns were not found elsewhere. Limits: nothing discrete, no batch, no GPU. The solve layer is ready for it; the compile layer needs element models that can be differentiated, which is cheaper to decide before M2. |
