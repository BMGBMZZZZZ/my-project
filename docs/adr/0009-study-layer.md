# ADR-0009: A study layer in Python, apart from the kernel

- Status: Proposed
- Date: 2026-12-07
- Deciders: project lead

## Context

ADR-0008 added short-circuit currents and foresaw archiving the project
after M2S. Instead the kernel gets its first user: steps 3 and 4 of the TR4
microgrid study, the comparison of four station layouts and the choice of
bus-tie positions (`docs/study/FRAMEWORK.md`, framework text v1.3). That
work is batch runs over scenarios and operating modes, automatic actions
after a contingency, and pass/fail criteria with project-specific limits.
None of it is a property of a power-flow solver.

`main` as it stood before this work is kept as the branch
`archive/main-2026-12-07`.

## Decision

**Two lines of work, one boundary** (framework 9.1).

- The **kernel** is what it was: the Rust crates and the `perunit` Python
  package. It knows networks, power flow and short circuit. It does not know
  scenarios, modes, criteria, or TR4.
- The **study layer** is a Python package of its own, `perunit_study`, in
  `python/perunit_study/`, shipped in the same wheel
  (`[tool.maturin] python-packages`). It imports `perunit`; `perunit` never
  imports it.

**Three entries.** The study layer reaches the kernel through
`perunit_study.kernel` and nowhere else: build a network, solve a power flow
(`perunit.runpp`), compute short-circuit currents (`perunit.calc_sc`). It
reads results from pandapower's result tables, as any user of `perunit`
does, and touches no internals. A network is a pandapower network, because
that is what the kernel reads.

**State is explicit** (framework 9.3). The solve function of the study layer
is `network + input state -> result + output state`; the state is tap
positions, capacitor steps and switch positions, earthing-transformer
breakers included. A scan starts each case from the initial state; a time
series would chain the states. The kernel keeps no state between calls, so
nothing has to change there.

**One generic structure** (framework 8.4): rows, columns and a judge
function, all replaceable. Step 3-4 is scenarios x modes; later steps are
other rows and columns with other judges.

**Limits live in a file.** Every threshold and assumed value is in
`python/perunit_study/config/criteria.json` and registered in
`docs/study/ASSUMPTIONS.md`. A result carries the hashes of its inputs and a
copy of the configuration.

**Inputs are not copied.** Topologies, modes, events, sections and the
network builder script live in two other repositories. The study layer
loads them from checkouts; CI pins both by commit.

**What changes in the kernel is decided there.** If the study needs an
element or a result the kernel lacks, that is a kernel change with its own
conformance test (ADR-0003), not a workaround in the study layer. E1 (the 54
published TR4 sections) found no such gap.

## Why this way

- The kernel's rule is "same inputs, same conventions, same results as
  pandapower". Study rules have no pandapower counterpart to hold them to;
  mixed into the kernel they would have no conformance test. Apart, each
  side keeps its own kind of evidence: conformance for the kernel, hand
  calculations and comparison runs for the study.
- Batch loops and control loops are written in Python first (framework 9.1).
  One solve takes about 5 ms; the 50 000 cases of E2 take minutes, the
  600 000 power flows of E3 under half an hour on four cores. A batch
  layer in Rust (the M3 that ADR-0008 left unstarted) is not needed yet.
- Shipping the package in the same wheel lets `cargo xtask python` test it
  against the built wheel with no new step and no change to any crate.

## Alternatives

- **Study rules inside `perunit`.** Rejected: see above; it would also make
  TR4's conventions part of a general engine.
- **A separate distribution or repository.** Cleaner packaging, but a second
  build and a version matrix for a layer that changes together with its
  first study. Can be split off later: the import boundary is already there.
- **Copying the input files into this repository.** Rejected: two copies
  drift. Hashes in every result say what was used.

## Consequences

- The Python CI job checks out two more repositories at pinned commits. The
  pins move by pull request.
- `perunit_study` needs pandapower at run time (the builder script creates
  pandapower tables); `perunit` still does not. The extra is
  `perunit[study]`.
- Building a network through the builder script takes most of a second, so
  the study layer builds once per set of balancing converters and rewrites
  tables after that. A test compares the rewritten network with a freshly
  built one; that test is what keeps the shortcut honest.
- Delivered: E1 to E4. The controls of E3 (tap changers, capacitors) are an
  outer loop in the study layer around the unchanged solve function; the
  kernel still solves one power flow per call. Declared and refused by name
  (`perunit_study.interfaces`): E5, E6 and K1 to K4 of the framework. The
  short circuit of an island fed by converters alone (framework 7.2) is the
  first thing the study needs that the kernel lacks; it is left unevaluated
  and recorded, not worked around.
