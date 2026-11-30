# Explainable diagnostics for power flow

Direction 2 of the [exploration line](../../docs/ROADMAP.md#exploration-line).
Prototype written in two working sessions, 2026-11-29 and 2026-11-30.

## Question

When a power flow fails, or returns something that is wrong, can a tool name
the table cell that is to blame, show the evidence and propose a change it has
tried, without burying the user in findings on networks that are fine?

## Conclusion

**Pending.** The full evaluation (647 cases) was still running when this file
was first committed; the numbers and the conclusion replace this paragraph in
the next commit. Known so far: on the 30 hand-written scenarios the first
finding points at the faulty element in 29 (the rules were developed against
these scenarios, so this says what they were built for, not how they
generalise), and the 30 checks in `test_pudiag.py` pass.

## What the prototype does

`pudiag.diagnose(net)` takes a pandapower network and returns a list of
diagnostics. A diagnostic is data: a code, the table cell it points at, the
evidence, a likely cause, proposed fixes, a severity. `report.to_text()`
renders the list in the style of a compiler, `report.to_json()` for programs.

```text
error[PU0240]: load is far larger than its peers
  --> load[10].p_mw = 14000 MW   (bus 13, 138 kV)
   |
   = evidence: the other 96 loads at 138 kV: median 36.9 MVA, largest 299 MVA; this one is 380 times the median
   = likely cause: kilowatts entered as megawatts
   = help: divide by 1000   [verified: power flow converges in 3 steps, voltages 0.943 to 1.050 p.u.]
           net.load.at[10, "p_mw"] = 14.0
           net.load.at[10, "q_mvar"] = 1.0
```

For the same network `pandapower.runpp` says `LoadflowNotConverged: Power Flow
nr did not converge after 10 iterations!`, and `pandapower.diagnostic` prints
about 70 lines of which one is to the point ("overload found: Power flow
converges with load scaled down to 0.1 percent"); it does not name the load.
All three outputs are in [`results/samples/`](results/samples/).

Findings come from three sources.

1. **Data checks that compare an element with its own network**, not with a
   fixed band of plausible values: peers at the same voltage level (a value
   has to be 100 times their median and 5 times the largest of them), the
   rating of the branches that feed a bus, the standard type the element
   refers to, the transformer's rated voltages against its buses. Ratings
   that are all nines (99999, 9900, 99.999) are read as "no rating".
2. **Phase-shift bookkeeping.** Transformer shifts are summed along a spanning
   tree; what is left over around a closed loop, between two external grids,
   or across an open switch is a finding. The last one is the check before
   closing a ring: the power flow does not notice it while the switch is open.
3. **The solver.** If the power flow fails: a continuation in the load level
   from the no-load state says what share of the specified injections the
   network carries; the branch across which the voltage magnitude drops most
   at that point says where; taking the largest injections out of service
   one at a time says whether a single element is to blame. If it converges
   to voltages outside 0.8 to 1.2 p.u., that is an error, not a result.

Every proposed fix is applied to a copy of the network and the power flow is
run again with perunit's Newton kernel. A fix is marked `verified` if the power
flow, which failed or gave implausible voltages before, then converges to
plausible ones; `tried, did not help` if it does not; `tried, not conclusive`
if the power flow converged before as well. A warning whose fix decides between
failing and solving becomes an error, and what the solver saw becomes a note
once a data error with a verified fix accounts for it: one cause, one finding.

| Code | Finding |
|---|---|
| PU0101, PU0102, PU0103, PU0104 | no reference; section cut off from every external grid (with the switches and branches that would reconnect it); bus-bus switch across voltage levels; reference to a bus that does not exist |
| PU0201 to PU0207 | line without reactance, negative resistance, length or impedance far beyond its peers, negative reactance (note), impossible or unusual transformer short-circuit data |
| PU0208 to PU0215 | transformer the wrong way round, rated voltage against bus voltage, tap position out of range, line charging power beyond the line's rating, missing value, value that differs from the element's standard type, lone negative load |
| PU0220, PU0221, PU0230, PU0231 | voltage setpoint far from 1 p.u. (or in kV), two setpoints at one bus, bus nominal voltage against its lines |
| PU0240, PU0241 | injection far beyond what can reach its bus or beyond its peers; a whole table beyond the ratings |
| PU0301 to PU0304 | phase shifts that do not close around a loop, between external grids, with a flat start, across open switches |
| PU0400 to PU0404 | what the solver found: share of the injections the network carries and where it gives way, the one element without which it solves, no acceptable state even without load, a solution that exists but is not reached from the start vector |
| PU0501 | converged to voltages outside 0.8 to 1.2 p.u. |

## Method

**Tools compared**, on the same broken network: what `pandapower.runpp(net)`
says; `pandapower.diagnostic(net)`; `pudiag.diagnose(net)`. pandapower 3.5.6.

**Faults.** Each case is one fault with known ground truth: the table, row and
column a perfect diagnosis would name.

- 30 hand-written scenarios on `case118` and `mv_oberrhein`
  ([`scenarios.py`](scenarios.py)), written to characterise
  `pandapower.diagnostic` before the prototype existed. The rules were
  developed against these; their results say what the rules were built for.
- Random faults ([`faults.py`](faults.py)): 30 fault classes on 7 networks
  (`mv_oberrhein`, `case118`, `example_multivoltage`, CIGRE MV with
  generation, `case300`, `case_illinois200`, `case1354pegase`), three draws
  per class and network (one on `case1354pegase`), with seeds no development
  run had used. The element and the size of the fault are random; the classes
  are not: they were written by the author of the rules, which flatters the
  result. Classes expected to be missed are in the list (a load 30 times too
  large that the network can carry, active and reactive power swapped, a tap
  changer on the wrong side).

**Healthy networks**, for false alarms: 17 from pandapower's library that were
looked at while the rules were written, and 30 that were not. Three networks
of the second group were run once in a smoke test of the harness and moved to
the first; one of them, `case145`, led to a correction (a negative
`vk_percent` is how pandapower writes the branch of an equivalent, not an
impossible value).

**Scoring.**

- pudiag: findings are ordered by severity, then confidence. *Exact, first*:
  the first finding points at the faulty element (or, for a fault with no
  single element to blame, has the code that says so). *Named, first*: the
  first finding names it among its related elements or in a proposed fix (an
  island is located at its buses, and the opened switch appears as the fix).
  Notes do not count as findings.
- `pandapower.diagnostic`: *names the element* if the faulty row appears
  anywhere in the result dictionary under a key that names its table. This is
  generous: the same result usually names other elements too, and for a fault
  in a whole table a key such as `load: True` counts.
- `runpp`: the exception and whether its message contains the element, or
  what it returns.

A fix counts as *verified* as defined above; it does not mean the data is
right afterwards, only that the power flow is plausible again.

## Results

Full tables: [`results/summary.md`](results/summary.md). Raw data:
[`results/results.json`](results/results.json).

Pending, see the conclusion above.

## Side finding: pandapower's built-in `case57`

On the healthy networks the prototype raised one error that turned out to be
right. `pandapower.networks.case57()` (3.5.6) converges, to a lowest voltage of
0.720 p.u. at bus 30; 33 of its 57 buses are below 0.9 p.u. MATPOWER's
`case57`, solved here from the original file with MATPOWER's branch model and
perunit's kernel, has a lowest voltage of 0.936 p.u. at bus 31 (the same bus,
MATPOWER counts from 1) and no bus below 0.9. In pandapower's copy all 17 tap
changers sit on the high-voltage side while the ratios in the MATPOWER file
apply at the from-bus, which is the low-voltage bus; with `tap_side = "lv"`
pandapower's copy agrees with the MATPOWER solution to 2e-12 p.u.

This matches an issue that is open upstream, e2nIEE/pandapower#3185 ("from_ppc
/ from_mpc apply the tap ratio and phase shift to the wrong winding when the
ppc FROM bus is the LV bus"), with open pull requests #3186 and #3295 (as of
2026-11-30; titles read through the search API, not the discussions). It is
not a discovery of this project. What the prototype adds is that a diagnostic
which treats "converged to 0.72 p.u." as an error surfaces it without anyone
looking for it. `pandapower.diagnostic` reports invalid values on the same
network (short-circuit voltages above 20 %) and not the voltages.

## Limits

- Python, on pandapower's data model. The numeric problem is taken from
  pandapower by intercepting the call to its Newton kernel, which is not a
  public interface; the prototype is pinned to 3.5.6.
- Balanced AC power flow. No checks for three-winding transformers beyond
  their ratings and shifts, none for controllers, reactive limits, DC lines,
  asymmetric elements.
- The fault classes and the rules have one author. No network that a user
  actually got stuck on was tested.
- The comparison with the standard type helps only where elements were
  created from one: on `mv_oberrhein`, `example_multivoltage` and the CIGRE
  network, not on the converted MATPOWER cases.
- Peer comparison needs five peers and a slip that towers over them; a
  network whose loads span four orders of magnitude gives it nothing to hold
  on to. The thresholds (100 times the median, 5 times the largest peer, 0.8
  to 1.2 p.u.) are choices, not derived quantities.
- The continuation scales all injections together in steps that are halved
  on failure, down to 1/8192. It is not a predictor-corrector continuation
  power flow and its "share carried" is a lower bound to within the last step.
- A fix is verified against convergence and a voltage band, nothing more.
- Nothing here is fast: a diagnosis is tens of power flows through Python.

## Prior art

- `pandapower.diagnostic`: 22 checks, about half of them of the form "does it
  converge if all X are scaled or replaced"; reports the kind of problem and
  lists of elements, fixed bands for plausible values.
- Power Grid Model's input validation: structured errors with component ids
  for values out of range, before the calculation.
- powerio: coded diagnostics for reading and converting network files.
- The continuation power flow (Ajjarapu and Christy, IEEE Trans. Power
  Systems 7(1), 1992) and the identification of weak buses from the
  linearised system (Gao, Morison and Kundur, IEEE Trans. Power Systems 7(4),
  1992) are textbook; the prototype uses a much plainer version of the first.

In the survey made for this project (see the M0 report) no open-source power
flow was found that turns a failed solve into element-level findings with
fixes it has tried. That is a statement about the survey, not a claim to be
first.

## What it means for the engine

The four questions of the exploration line:

| | |
|---|---|
| Whose problem | Anyone who builds or imports a network. `runpp` either raises without naming an element or returns normally with a section missing or a setpoint in kV (numbers above). |
| What exists | Rule lists with fixed bands (pandapower, Power Grid Model). Not: findings relative to the network, evidence from the solver, fixes that were tried. |
| Can it be shown | Yes, and cheaply: injected faults with ground truth, the same three-way comparison, false alarms on a library of healthy networks. |
| Can it be built | The prototype is about 1 800 lines of Python. In the engine it needs things the layers have to provide from M1 on, listed below. |

Requirements this puts on the main line, cheaper to meet in M1 and M2 than to
retrofit:

1. **Provenance in the compile layer.** For every row and every branch entry
   of the numeric problem: which user elements are behind it, including buses
   fused by switches and auxiliary rows; and for everything that was left out,
   what and why. In pandapower this has to be reconstructed from lookup
   tables after the fact.
2. **Dropping is a result, not a side effect.** A section without a reference
   is reported by the compile layer as data. Whether that is an error is the
   caller's decision, but it is never silent.
3. **A failed solve is a value.** Iterates, mismatch history and the last
   Jacobian stay available (the kernel has this since M0), and the
   continuation in the load level becomes a service of the solve layer with a
   proper predictor and step control.
4. **Cheap what-if solves.** Verifying a fix or removing a candidate is a
   re-solve after a small edit: the same need as N-1 and scenarios (M3), so
   the batch layer should carry both.
5. **One diagnostic type across layers**: code, location in the user's
   tables, evidence, fixes. The API layer renders it; no layer formats text.

The decision whether this becomes a signature feature is taken at the end of
M2, by ADR, together with the other prototypes.

## Reproduce

In a virtualenv with the packages of `validation/requirements.lock`:

```bash
cargo xtask python
```

```bash
cd experiments/diagnostics && python -m pytest -q
```

```bash
python evaluate.py run && python evaluate.py report && python evaluate.py samples
```

```bash
python -m pudiag path/to/pandapower_network.json
```

The run time of the evaluation on four cores is recorded in `results/summary.md`.

## Files

| | |
|---|---|
| `pudiag/model.py` | diagnostics as data; text and JSON rendering |
| `pudiag/network.py` | the numeric problem as pandapower builds it, the kernel call, trial edits |
| `pudiag/checks.py` | data checks and phase-shift bookkeeping |
| `pudiag/evidence.py` | continuation, weakest buses, steepest branch, culprit by removal |
| `pudiag/__init__.py` | `diagnose`: order of work, verification of fixes, one cause one finding |
| `scenarios.py`, `faults.py` | hand-written scenarios; random fault injection with ground truth |
| `evaluate.py` | the three-way comparison and the tables |
| `test_pudiag.py` | 30 checks of the prototype against itself |
| `results/` | `results.json`, `summary.md`, side-by-side sample reports |
