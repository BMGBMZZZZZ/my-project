# ADR-0006: Element models are written once, over any number type

- Status: Accepted
- Date: 2026-11-30
- Deciders: project lead (decision), core developer (design)

## Context

The prototype of a differentiable power flow
([experiment](../../experiments/differentiable/README.md)) showed that the
derivative of a power flow's results with respect to the columns of
pandapower's tables costs about one more power flow, and that the solve
layer already has what it needs. What is missing is the way back from the
numeric problem to the columns: the derivative of every element's
admittances with respect to its parameters. The prototype got it by writing
the element models a second time, in JAX.

The question: how does the compile layer make its element models
differentiable, and from when?

## Options

1. **Element models generic over the number type.** A model is a function of
   its parameters over a trait `Real`. On `f64` it gives the admittances; on
   dual numbers it gives their derivatives with respect to the parameters,
   from the same formulas in the same pass.
2. **Hand-written derivatives** next to every model. Nothing changes now;
   every element costs twice later, and a wrong derivative is silent.
3. **A second implementation in a framework**, as in the prototype. No change
   in Rust; two sets of formulas that drift, and a dependency on a framework.

## Decision

Option 1, decided by the project lead on 2026-11-30, from M2 on and applied
now to the models M1 has.

- `perunit_compile::scalar`: the trait `Real` (the four operations, square
  root, sine and cosine, a constant), implemented for `f64` and for
  `Dual<N>`, a value with its derivatives with respect to `N` parameters;
  `Cx<T>`, a complex number over any `Real`.
- `perunit_compile::models`: for every element a struct of **parameters**
  (fields of type `T`, named as pandapower's columns, in pandapower's units),
  a struct of **settings** (plain data: where the element sits, how many run
  in parallel, whether and where a tap changer acts) and one function
  `model<T: Real>(&Parameters<T>, &Setting) -> ...`.
- The compile layer checks the data, reports errors by element and calls the
  models on `f64`. Checks and error messages are not generic: they see plain
  numbers.

Rules for a model:

- **One formula.** No branch that picks a different formula by the value of a
  parameter, where one formula serves (the star-delta transformation of the
  transformer is written so that a missing magnetising branch needs no
  special case).
- **Where a value decides** (the sign of an impedance, a square root of
  something not positive), it decides as a constant: the derivative is that
  of the branch taken.
- **What can be differentiated is a parameter; what cannot is a setting.**
  A count, a side, a kind is a setting. A tap position is a parameter, also
  at its neutral position.
- **A test per model** compares the derivatives from dual numbers with
  central differences, for every output and every parameter.

Not decided here: the function that carries a derivative from the result
tables back to the element tables, and whether sensitivities become a
feature. That is the decision at the end of M2
([roadmap](../ROADMAP.md), directions 2 and 4).

## Consequences

- Lines, two-winding transformers and shunts are written this way now; the
  conformance tests against pandapower pass unchanged (admittance matrix to
  1e-10, result tables to 1e-6).
- Elements added in M2 (three-winding transformers, impedances, wards,
  voltage-dependent loads) are written this way from the start.
- Injections (loads, generators) are linear in their parameters and stay as
  they are; the formulas of the result tables are not generic yet and become
  so when the feature that needs them is built.
- Forward mode with one dual component per parameter costs `N + 1` times the
  arithmetic of a model for all its derivatives; with at most twelve
  parameters per element that is negligible next to a factorization. It runs
  only when derivatives are asked for.
- The compile layer gains no dependency: `Dual` and `Cx` are about 250 lines
  of its own.
- The layer boundary of [ADR-0001](0001-layered-architecture.md) is not
  touched: the solve layer still sees numbers only.
