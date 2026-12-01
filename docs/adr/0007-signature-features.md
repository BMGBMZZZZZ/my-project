# ADR-0007: Signature features: diagnostics and sensitivities

- Status: Accepted
- Date: 2026-12-01
- Deciders: project lead

## Context

The roadmap set aside M0 to M2 for prototypes of candidate signature
features and the end of M2 for choosing one or two, to be built in M4. Three
directions were approved for prototypes:

| | Direction | Prototype |
|---|---|---|
| 2 | Explainable diagnostics: when a power flow fails or returns something wrong, name the table cell, show the evidence, propose a fix that was tried | [write-up](../../experiments/diagnostics/README.md) |
| 4 | Differentiable power flow: derivatives of the results with respect to the columns of pandapower's tables | [write-up](../../experiments/differentiable/README.md) |
| 6 | Controls inside the Newton iteration | none |

## Decision

**Directions 2 and 4 are the signature features of perunit, to be built in
M4, direction 2 first.**

Direction 6 is not chosen. It may be prototyped in the exploration time of
M3 if there is reason to; it has no claim on M4.

Both features are built with the claims their prototypes support and no
wider:

- **Diagnostics**: where a power flow fails or its result is implausible,
  say where and why, and try the fix. The prototype's first finding named
  the changed row in 93 % of such faults (`pandapower.diagnostic`: 50 %),
  and in 39 % against 51 % where the result looks normal. The feature is
  not presented as a general data check that beats pandapower's.
- **Sensitivities**: exact derivatives with respect to the columns of the
  element tables at about the cost of one more power flow, as a function of
  the engine, with PyTorch and JAX operators as thin optional layers. The
  method is known; what is offered is the level (the columns an engineer
  edits) and the correctness. Not offered: batches on GPUs, derivatives
  across discrete changes.

## Why these two

- They share their foundations, which M1 and M2 have laid: provenance from
  every row of the problem to the elements behind it, refusals that name
  the element, the Jacobian and its factors at the solution, element models
  generic over the number type ([ADR-0006](0006-generic-element-models.md)),
  a continuation that says how far a network has a solution.
- They serve one moment: an engineer looking at a result, or at the lack
  of one, and asking why.
- Each has evidence from a prototype that was checked against something
  independent, including evidence of where it is weak.

## Consequences

- M3 (batch engine) is built so that both can use it: a diagnosis and a
  sensitivity are per network and per operating point.
- The prototypes stay in `experiments/` as they are. Building the features
  means writing them in the engine, not moving that code.
- What the diagnostics prototype asked of the engine and M2 has not
  delivered is carried into M4: the solver evidence it withheld wherever
  pandapower models something inside its iteration can now be given for
  voltage-dependent loads and reactive limits, which are in the engine.
- The formulas of the result tables are not generic over the number type
  yet; sensitivities of flows and losses need that (noted in ADR-0006).
