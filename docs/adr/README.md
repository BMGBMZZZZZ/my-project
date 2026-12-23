# Architecture decision records

One file per decision that is expensive to reverse. Each record states the
context, the options that were on the table, the decision, the evidence behind
it and what follows from it. Records are never rewritten after acceptance;
a later decision supersedes an earlier one and says so.

| No. | Title | Status |
|---|---|---|
| [0001](0001-layered-architecture.md) | Layered architecture and crate boundaries | Accepted |
| [0002](0002-linear-solver.md) | Linear solver: pure-Rust default, KLU optional | Accepted |
| [0003](0003-conformance-strategy.md) | Conformance against pandapower at three levels | Accepted |
| [0004](0004-model-data-layout.md) | Data layout of the model layer: struct-of-arrays tables that mirror pandapower's | Accepted |
| [0005](0005-numeric-contract-v1.md) | Numeric contract, version 1: what the compile and the solve layer share | Accepted |
| [0006](0006-generic-element-models.md) | Element models are written once, over any number type, so that they can be differentiated | Accepted |
| [0007](0007-signature-features.md) | Signature features: diagnostics and sensitivities | Accepted |
| [0008](0008-short-circuit-before-archiving.md) | Short-circuit currents before the project is archived | Accepted |
| [0009](0009-study-layer.md) | A study layer in Python, apart from the kernel | Accepted |
| [0010](0010-extension-tables.md) | Tables of perunit's own, beside pandapower's; the first is `earthing` | Accepted; amendment 1 (the neutral of a winding of a three-winding transformer) accepted 2026-12-22 |
| [0011](0011-a-network-per-fault-location.md) | A network per fault location, for power station units | Proposed — awaiting the project lead |

To add one: copy [`0000-template.md`](0000-template.md), take the next number,
open a pull request. Decisions that change one of the fixed rules of the
project brief (layer boundaries, correctness before speed, pandapower
compatibility, pure-Rust default build, licence hygiene, no overclaiming) need
the project lead's sign-off before they are marked Accepted.
