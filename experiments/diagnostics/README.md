# Explainable diagnostics for power flow

Direction 2 of the [exploration line](../../docs/ROADMAP.md#exploration-line).
Prototype written in two working sessions, 2026-11-29 and 2026-11-30.

## Question

When a power flow fails, or returns something that is wrong, can a tool name
the table cell that is to blame, show the evidence and propose a change it has
tried, without burying the user in findings on networks that are fine?

## Conclusion

Yes for faults that make the power flow fail or return visibly wrong results;
about six times in ten for faults that leave a normal-looking result; and with
more false alarms on unfamiliar networks than the networks it was developed on
had suggested.

On 523 randomly injected faults (second run, numbers of the first run in
brackets, see [Results](#results)):

| | pudiag | `pandapower.diagnostic` | `runpp` |
|---|---|---|---|
| names the faulty element | in its **first finding: 447 (85 %)** [448 of 522] | somewhere in its result: 264 (50 %), 222 (42 %) not counting elements it also names on the healthy network; a median of 7 elements named at a time | 301 raise; **in none** does the message contain the element |
| ... where `runpp` raises or returns NaN or implausible voltages (358) | 349 (97 %); never silent | 176 | |
| ... where `runpp` returns a normal-looking result (165) | 98 (59 %); silent on the other 67 | 88 | |
| proposes a fix that it has tried and that makes the power flow plausible again | 235 (45 %) | none | |
| findings per broken network | median 1, at most 4 | | |
| healthy networks without an error or warning | 36 of 47 | 14 of 47 | |
| median time per network | 0.14 s | 0.55 s | 0.03 s |

What the numbers do not show:

- **The first run was the honest test, and it corrected the prototype.** With
  the rules frozen, 30 healthy networks that nobody had looked at gave 10 with
  an error; the 14 used for development had given one, and that one was
  right. Of the ten, three were right for the reason given
  [below](#side-finding-pandapowers-copies-of-matpower-cases), three reported
  voltages of 0.56 p.u. that are in the published data, one could not be
  checked, and three were false alarms outright (quadrature boosters, a long
  cable, a case that Newton's method cannot solve). Phase-shifting
  transformers and generator setpoints slightly outside 0.85 to 1.15 p.u.
  added false findings to five more. Every false finding came from a rule
  with a fixed band or a fixed assumption instead of a comparison with the
  network. The rules were revised; after that there is no unseen healthy
  network left to test on.
- **What it misses, it misses silently.** Active and reactive power swapped
  (0 of 19), a tap changer on the wrong side (0 of 10), a transformer rating
  in kVA (6 of 19 in the first finding, where `pandapower.diagnostic` names
  13), a load 30 times too large that the network can carry.
- **The fault classes were written by the author of the rules.** Elements and
  magnitudes are random, the classes are not. No network that a user actually
  got stuck on was tested.

Recommendation: a candidate for a signature feature. The value is plain (not
one of 322 exceptions raised by `runpp` on broken networks contained the
faulty element), it can be shown with a benchmark anyone can rerun, and the
part that existing tools do not have is the part the engine is best placed to
do: evidence from the solver and fixes that were tried. It needs things from
the compile and solve layers that are cheaper to build in from M1 than to
retrofit; they are listed [at the end](#what-it-means-for-the-engine). The
decision is taken at the end of M2 with the other prototypes.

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
2. **Phase-shift bookkeeping.** Vector-group shifts (multiples of 30 degrees)
   are summed along a spanning tree; what is left over around a closed loop,
   between two external grids, or across an open switch is a finding. The
   last one is the check before closing a ring: the power flow does not
   notice it while the switch is open.
3. **The solver.** If the power flow fails: a continuation in the load level
   from the no-load state says up to what share of the specified injections
   a solution is found; the branch across which the voltage magnitude drops
   most at that point says where; taking the largest injections out of
   service one at a time says whether a single element is to blame. If it
   converges to voltages outside 0.8 to 1.2 p.u., that is an error, not a
   result.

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
| PU0208 to PU0215 | transformer the wrong way round, rated voltage against bus voltage, tap position out of range, line charging power far beyond the line's rating, missing value, value that differs from the element's standard type, lone negative load |
| PU0220, PU0221, PU0230, PU0231 | voltage setpoint far from 1 p.u. (or in kV), two setpoints at one bus, bus nominal voltage against its lines |
| PU0240, PU0241 | injection far beyond what can reach its bus or beyond its peers; a whole table beyond the ratings |
| PU0301 to PU0304 | vector groups that do not close around a loop, between external grids, with a flat start, across open switches |
| PU0400 to PU0404 | what the solver found: the share of the injections up to which a solution exists and where the voltage gives way, the one element without which it solves, no acceptable state even without load, a solution that exists but is not reached from the start vector |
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
  per class and network (one on `case1354pegase`). The element and the size
  of the fault are random; the classes are not. Classes expected to be
  missed are in the list.

**Healthy networks**, for false alarms: 47 from pandapower's library. Group A
(17) was looked at while the rules were first written. Group B (30) was not;
three networks first assigned to it were run once in a smoke test of the
harness and moved to group A, and one of them, `case145`, led to a correction.

**Two runs.**

1. *Rules frozen* ([`results/frozen/`](results/frozen/)): random faults with
   seeds no development run had used; group B unseen. This is the estimate of
   how the rules generalise.
2. *Rules revised* on what the first run showed on group B
   ([`results/`](results/)): random faults drawn afresh, so the fault numbers
   are again from unseen cases. The healthy networks are all seen by now.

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
  in a whole table a key such as `load: True` counts. The second run also
  records whether the element is named on the healthy network as well (on
  `case118` the diagnostic lists 13 transformers for their short-circuit
  voltage whatever the fault). It is also strict in one place: for an island
  the diagnostic does report the section that is cut off, which is the right
  kind of finding, but the score asks for the switch or line that was opened.
- `runpp`: the exception and whether its message contains the element, or
  what it returns.

A fix counts as *verified* as defined above; it does not mean the data is
right afterwards, only that the power flow is plausible again.

## Results

Full tables: [`results/summary.md`](results/summary.md) (second run) and
[`results/frozen/summary.md`](results/frozen/summary.md) (first run). Raw
data: `results.json` next to each.

### Random faults

| | first run, rules frozen | second run, rules revised, new faults |
|---|---|---|
| cases | 522 | 523 |
| `runpp` raises / returns normal-looking / returns NaN or implausible voltages | 300 / 155 / 67 | 301 / 165 / 57 |
| pudiag, first finding points at the element | 418 (80 %) | 417 (80 %) |
| pudiag, first finding names it as related or in a fix | 30 (6 %) | 30 (6 %) |
| pudiag, named further down / other findings / nothing | 1 / 12 / 61 | 3 / 6 / 67 |
| pudiag, fix verified | 246 (47 %) | 235 (45 %) |
| `pandapower.diagnostic` names the element | 265 (51 %) | 264 (50 %) |
| ... and does not name it on the healthy network too | not recorded | 222 (42 %) |
| pudiag or `pandapower.diagnostic` crashed | 0 / 0 | 0 / 0 |

By class, second run (n; pudiag in the first finding; `pandapower.diagnostic`
attributable to the fault):

| pudiag clearly ahead | | about even | | pudiag behind or both blind | |
|---|---|---|---|---|---|
| load x1000 | 19; 19; 0 | dangling bus | 19; 19; 19 | transformer rating in kVA | 19; 6; 13 |
| generator x1000 | 13; 13; 0 | NaN value | 19; 19; 18 | P and Q swapped | 19; 0; 0 |
| static generator x1000 | 10; 10; 0 | negative line resistance | 19; 19; 19 | tap changer on the other side | 10; 0; 0 |
| island (names the opened switch) | 19; 19; 0 | load sign flipped | 19; 19; 19 | short-circuit voltage in p.u. | 19; 9; 3 |
| no external grid | 19; 19; 0 | line length x1000 | 19; 19; 18 | transformer phase shift | 19; 12; 0 |
| setpoint in kV / far off | 38; 38; 0 | line r and x x1000 | 19; 18; 17 | load x30 | 19; 9; 0 |
| two setpoints at one bus | 19; 19; 0 | switch across voltage levels | 19; 17; 17 | flat start (4 of 10 converge anyway) | 10; 6; 0 |
| bus nominal voltage | 19; 19; 0 | all loads x1000 / x3 | 38; 38; 32 | | |
| tap beyond range | 6; 6; 0 | transformer swapped | 19; 19; 13 | | |
| line reactance zero | 19; 19; 13 | vkr larger than vk | 19; 19; 12 | | |
| | | all line capacitances x1000 | 18; 18; 9 | | |

`pandapower.diagnostic` is good at values that are invalid on their own (a
NaN, a negative resistance, a bus that does not exist). pudiag adds the
faults that only show against the rest of the network or in the solver: one
load among a hundred, a setpoint in kilovolts, the switch that cut a section
off.

### Hand-written scenarios

First finding names the element in 29 of 30 in both runs
(`pandapower.diagnostic`: 15, of which 13 attributable). The rules were built
on these.

### Healthy networks

| | first run | second run |
|---|---|---|
| group B, 30 networks: no error or warning from pudiag | 20 | 22 |
| group A, 17 networks | 14 | 14 |
| `pandapower.diagnostic` reports nothing, of 47 | 14 | 14 |

The 11 networks on which pudiag still raises something, second run:

| network | finding | verdict |
|---|---|---|
| `case57`, `case1888rte`, `case2848rte`, `case3120sp` | PU0501, converged to implausible voltages | right: pandapower's copy differs from the MATPOWER original by 0.22 to 0.46 p.u. (next section) |
| `case6470rte`, `case6495rte`, `case6515rte` | PU0501, lowest voltage 0.56 p.u. | true of the data: MATPOWER's own solution has those buses at 0.56 p.u. Not a defect of the copy |
| the same RTE cases and `case145` | PU0220 (warning), setpoints of 0.848 and 1.153 to 1.171 p.u. | as published; unusual, not wrong |
| `GBnetwork` | PU0501 | not checked: no original in the MATPOWER distribution |
| `case11_iwamoto` | PU0403, Newton finds no acceptable state even without load | `runpp` fails on it too; the case is a known hard one for Newton's method, and the finding says no more than that the undamped iteration fails. Not a diagnosis |
| `case145` | PU0501, one bus at 1.21 p.u. | false alarm: that voltage is in MATPOWER's solution as well |
| `case2869pegase` | PU0206, PU0207 (warnings): one line impedance and one short-circuit voltage far from their peers | false alarms |

## Side finding: pandapower's copies of MATPOWER cases

On the healthy networks the first error the prototype raised turned out to be
right. `pandapower.networks.case57()` (3.5.6) converges, to a lowest voltage of
0.720 p.u.; 33 of its 57 buses are below 0.9 p.u. MATPOWER's `case57`, solved
here from the original file with MATPOWER's branch model and perunit's kernel,
has a lowest voltage of 0.936 p.u. at the same bus and none below 0.9. In
pandapower's copy the tap changers sit on the high-voltage side, while the
ratios of the MATPOWER file apply at the from-bus, which is the low-voltage
bus; with the tap changers moved there pandapower's copy agrees with the
MATPOWER solution to 2e-13 p.u.

[`upstream_cases.py`](upstream_cases.py) repeats this for the 25 cases of
pandapower's library whose originals were taken from the MATPOWER
distribution ([table](results/upstream_cases.md)); one of them, `case33bw`,
is skipped because its file converts units in code. Largest difference in voltage magnitude
between pandapower's copy, solved by pandapower, and the original:

| | cases | difference as shipped | after moving the tap changers to MATPOWER's from-bus |
|---|---|---|---|
| agree | `case4gs`, `case5`, `case6ww`, `case14`, `case30`, `case_ieee30`, `case39`, `case89pegase`, `case1354pegase`, `case2869pegase` | below 1e-9 | |
| tap changers at the other bus | `case57`, `case24_ieee_rts`, `case9241pegase` | 0.22, 0.039, 0.054 | below 1e-10 |
| | `case1888rte`, `case2848rte`, `case3120sp` | 0.46, 0.27, 0.26 | about 1e-4 |
| | `case300` | 0.11 | 0.021 |
| differ for another reason, not identified here | `case9`, `case118`, `case145`, `case_illinois200` | 0.040, 0.014, 0.013, 0.028 | unchanged |
| agree to within 1e-3 | `case6470rte`, `case6495rte`, `case6515rte` | 8e-4 | unchanged |

This matches an issue that is open upstream, e2nIEE/pandapower#3185 ("from_ppc
/ from_mpc apply the tap ratio and phase shift to the wrong winding when the
ppc FROM bus is the LV bus"), with open pull requests #3186 and #3295 (as of
2026-11-30; titles read through the search API, not the discussions). It is
not a discovery of this project. What is added here is the list of library
networks it affects, by how much, and that a diagnostic which treats
"converged to 0.72 p.u." as an error surfaces four of the seven without anyone
looking for them. The other three (`case24_ieee_rts`, `case300`,
`case9241pegase`) stay within 0.8 to 1.2 p.u., where that check has nothing
to see.

Two consequences for this project:

- The conformance reference of M0 compares perunit with pandapower on
  pandapower's own data, which is self-consistent and unaffected.
- A MATPOWER reader of our own has to be checked against MATPOWER's model,
  not against pandapower's converted copies. `upstream_cases.py` contains a
  small independent implementation of that model for the purpose.

## Limits

- Python, on pandapower's data model. The numeric problem is taken from
  pandapower by intercepting the call to its Newton kernel, which is not a
  public interface; the prototype is pinned to 3.5.6.
- Balanced AC power flow. No checks for three-winding transformers beyond
  their ratings and shifts, none for controllers, reactive limits, DC lines,
  asymmetric elements.
- The fault classes and the rules have one author. No network that a user
  actually got stuck on was tested.
- After the second revision no healthy network of pandapower's library is
  unseen. The first run's 20 of 30 is the last clean estimate, for rules
  that have since been corrected on exactly those networks.
- Bands remain: 0.8 to 1.2 p.u. for a plausible result, 0.85 to 1.15 p.u. for
  a setpoint, 100 times the median and 5 times the largest peer for a slip.
  They are choices, and two of the remaining false alarms come from them.
- A phase shift counts as a vector group only if it is a multiple of 30
  degrees; a wrong shift on a phase-shifting transformer is not seen, and in
  radial operation a wrong vector group is seen only through the standard
  type, a sibling transformer or an open ring switch.
- The comparison with the standard type helps only where elements were
  created from one: on `mv_oberrhein`, `example_multivoltage` and the CIGRE
  network, not on the converted MATPOWER cases.
- Peer comparison needs five peers and a slip that towers over them; a
  network whose loads span four orders of magnitude gives it nothing to hold
  on to.
- The continuation scales all injections together in steps that are halved
  on failure, down to 1/8192. It is not a predictor-corrector continuation
  power flow, and where Newton stops it cannot tell a missing solution from
  an iteration that fails to find one. perunit's kernel has no step control
  yet; `case11_iwamoto` shows what that costs.
- A fix is verified against convergence and a voltage band, nothing more.
- Nothing here is fast: a diagnosis is tens of power flows through Python.

## Prior art

- `pandapower.diagnostic`: 22 checks, about half of which run the power flow
  again with something scaled or replaced; reports the kind of problem and
  lists of elements; fixed bands for plausible values.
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
| Whose problem | Anyone who builds or imports a network. `runpp` either raises without naming an element (322 of 322 exceptions on the broken networks of the second run) or returns normally with a section missing, a setpoint in kV, or voltages of 0.72 p.u. |
| What exists | Rule lists with fixed bands (pandapower, Power Grid Model). Not: findings relative to the network, evidence from the solver, fixes that were tried. |
| Can it be shown | Yes, and cheaply: injected faults with ground truth, the same three-way comparison, false alarms on a library of healthy networks. The first run also showed how such a benchmark keeps its author honest. |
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
   Jacobian stay available (the kernel has this since M0); the continuation
   in the load level becomes a service of the solve layer with a proper
   predictor and step control; and the Newton iteration gets a damped variant,
   so that "no solution" and "not found" can be told apart.
4. **Cheap what-if solves.** Verifying a fix or removing a candidate is a
   re-solve after a small edit: the same need as N-1 and scenarios (M3), so
   the batch layer should carry both.
5. **One diagnostic type across layers**: code, location in the user's
   tables, evidence, fixes. The API layer renders it; no layer formats text.
6. **Rules without fixed bands where a comparison with the network is
   possible.** Every false finding of the first run came from a fixed band or
   a fixed assumption.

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
python upstream_cases.py /path/to/matpower/data > results/upstream_cases.md
```

```bash
python -m pudiag path/to/pandapower_network.json
```

The evaluation takes about four minutes on four cores. The code of the first
run was not committed as a state of its own: it is commit `3ebeb05` plus four
corrections made after a smoke run (negative `vk_percent`, the lone negative
load, loops closed by a switch across voltage levels, no solver evidence on
missing values) and `FIRST_DRAW = 100` in `evaluate.py`. Its results are kept
as data in `results/frozen/`.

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
| `upstream_cases.py` | pandapower's library copies of MATPOWER cases against the originals |
| `test_pudiag.py` | 33 checks of the prototype against itself |
| `results/` | second run: `results.json`, `summary.md`; `frozen/`: first run; `samples/`: the three tools side by side; `upstream_cases.md` |
