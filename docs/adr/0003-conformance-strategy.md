# ADR-0003: Conformance against pandapower at three levels

- Status: Accepted; amended 2026-12-29 (see below, confirmed 2027-01-01)
- Date: 2026-11-29
- Deciders: core developer

## Context

Rule 2 of the project brief: correctness before speed. Every result has to be
checked against a reference implementation, pandapower first, with default
thresholds of 1e-6 p.u. in voltage magnitude and 1e-4 degree in voltage angle.

Two practical questions follow. Where does the reference come from, and at
which point in the pipeline do we compare? Comparing only final bus voltages
says *that* something is off, not *which layer* is responsible: a wrong
transformer model and a wrong Jacobian entry look the same from the outside.

## Options

**Reference data**

- A. Generate it in the test run by calling pandapower. Always fresh, but
  `cargo test` would need Python, and results could shift under us whenever a
  dependency updates.
- B. Commit it. Tests need nothing but Rust and are deterministic; the price is
  about 3 MB in the repository and a regeneration step.

**Comparison points**

- C. End results only (`res_bus`).
- D. Every layer boundary that has a pandapower counterpart.

## Decision

B and D.

`validation/generate_reference.py` runs pandapower once per network, with
every `runpp` option spelled out, and writes into
`validation/reference/<case>/`:

| File | Content | Checks |
|---|---|---|
| `net.json` | the network as `pandapower.to_json` writes it | input of the importer (M1) |
| `kernel.json` | Ybus, Sbus, V0, bus types handed to pandapower's Newton kernel, and the voltages it returned; map from pandapower bus index to matrix row | **solve layer** (live since M0); **compile layer** by comparing our Ybus and Sbus with these (M1) |
| `results.json` | every non-empty `res_*` table | **end to end** (M1) |
| `meta.json` | options, element counts, mismatch reached | provenance |

The kernel data is captured by wrapping pandapower's kernel call, not rebuilt
from result tables, so it is what pandapower actually solved.

Rules:

- pandapower and its numeric dependencies are pinned
  (`validation/requirements.txt`). Changing a pin means regenerating the
  reference in the same commit.
- CI regenerates the reference and fails if it drifts from the committed files
  by more than 1e-8 (`cargo xtask reference`).
- The public thresholds (1e-6 p.u., 1e-4 degree) live in one place,
  `perunit-testkit`. Solver-level tests additionally expect 1e-8 p.u. and
  1e-6 degree, because both sides solve identical numbers there and a
  regression that eats that margin deserves attention before it reaches the
  public threshold.
- The reference is solved to a mismatch of 1e-10 p.u., two orders tighter than
  pandapower's default, so the reference is much more accurate than the
  thresholds. Not tighter, because `mv_oberrhein` (1 MVA base) has a round-off
  floor near 1e-11 p.u.

## Evidence

- All seven reference cases load, satisfy their own equations to better than
  1e-9 p.u. (`perunit-testkit` test) and are reproduced by regeneration on the
  same machine (`generate_reference.py --check`).
- With pandapower's start vector and a tolerance of 1e-8 p.u., the Rust kernel
  ends at most 4.8e-10 p.u. and 4.5e-8 degree away from the reference (worst
  case: `case14`), with the same number of Newton steps as pandapower in every
  case. Reproduce: `cargo run --release --example exp-faer-sparse-lu`.
- The capture already paid for itself: it showed that pandapower compares
  `tolerance_mva` with the per-unit mismatch without dividing by the base
  power (`pypower/newtonpf.py`, pandapower 3.5.6). Our front end has to
  reproduce that to converge at the same point.

## Consequences

- A pandapower upgrade is a visible, reviewable event: new pins, regenerated
  files, and whatever conformance failures it brings.
- Networks are limited to what is committed. M2 widens the set to pandapower's
  network library; if the data outgrows the repository, the larger cases move
  to a generated-in-CI tier and only a core set stays committed.
- The reference encodes pandapower's modelling conventions, including the ones
  that are arguably quirks. Where we decide to differ, the difference needs an
  option, a default that matches pandapower, and a line in
  `docs/ARCHITECTURE.md`.
- MATPOWER remains a secondary reference for cases where pandapower's
  behaviour is in doubt.

## Amendment (2026-12-29)

Status: Accepted; confirmed by the project lead on 2027-01-01 as implemented.

The third consequence above asked for a default that matches pandapower
wherever perunit can differ from it. Two decisions of the project lead went
the other way (the sign of `i0_percent`, voltage-dependent loads), and the
audit of 2026-12-29, asked for to complete the engine, found more places
where pandapower's result is not the physical one or not the standard's. The
rule that follows from them:

- **The default is what holds physically, or what the standard says as far as
  it can be quoted.** A result nobody could defend is not kept for the sake of
  equality.
- **An option reproduces pandapower where a whole class of networks would
  otherwise not be comparable**: `negative_i0="pandapower"`,
  `voltage_dependent_loads="pandapower"`, and since the audit
  `enforce_q_lims="pandapower"`. The conformance tests and the library sweep
  use them.
- **Every other difference is numbered in a report** (M2 for the power flow,
  M2S and S for short circuits) with the size of its effect, and has a test
  that shows perunit's value against a hand calculation or a limit, and that
  pandapower's is another one where the comparison can be made.
- The comparison with pandapower then runs on networks and quantities that
  the difference does not touch, or on a network rewritten so that both read
  the same (`python/tests/reading.py`).
