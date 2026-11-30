# Explainable diagnostics for power flow

Direction 2 of the [exploration line](../../docs/ROADMAP.md#exploration-line).
Prototype written in two working sessions, 2026-11-29 and 2026-11-30.

## Question

When a power flow fails, or returns something that is wrong, can a tool name
the table cell that is to blame, show the evidence and propose a change it has
tried, without burying the user in findings on networks that are fine?

## Conclusion

Yes where the failure shows. Where the result looks normal the prototype is
behind pandapower's own diagnostic function. And the first two attempts at
measuring it flattered it: the numbers below are from the third.

424 distinct injected faults, both tools scored at the same levels
([method](#method)):

| | pudiag, first finding | `pandapower.diagnostic`, entries that are new against the healthy network |
|---|---|---|
| names the row that was changed | **315 (74 %)** | 212 of 420 (50 %) |
| ... or an element next to it | 320 (75 %) | 254 (60 %) |
| ... or the right table or kind of problem | 329 (78 %) | 288 (69 %) |
| where `runpp` raises or returns NaN or implausible voltages (278) | **258 (93 %)** | 138 of 276 (50 %) |
| where `runpp` returns a normal-looking result (146) | 57 (39 %), and 33 more in a note only | 74 of 144 (51 %) |
| blames another element first | 0 | not scored |
| proposes a fix on that row which it tried and which makes the power flow plausible again | 168 (40 %); it restores the healthy value in 136 (32 %) | none |
| errors and warnings per broken network | median 1, at most 2 | rows named: median 1, more than 100 in 8 of its 212 hits |
| healthy library networks without an error or warning | 37 of 47 | 14 of 47 |

`runpp` itself raised on 248 of the 454 broken networks (random faults and
scenarios); none of the messages contains the faulty element.

What to make of it:

- **The gain is in the failures that show**: 93 % against 50 %. That is where
  the solver has something to say (how far the network is from a solution,
  across which branch the voltage is lost, which one injection has to go) and
  where a fix can be tried against a power flow that fails.
- **Where nothing shows, weak evidence stays a note.** A load 380 times its
  peers, a line 1000 times as long as the others, a value that differs from
  the standard type are findings only once a second signal agrees: the
  ratings, or a failing power flow that the fix repairs. This was decided
  after the review (below) showed the alternative: warnings on every network
  with one large customer. It costs detections: a load with the wrong sign,
  line impedances 1000 times too large and a transformer rated in kVA are
  classes where `pandapower.diagnostic` is ahead.
- **Detection starts at gross slips.** A load has to be 30 to 100 times too
  large, a setpoint beyond 1.15 p.u., a vector group off by a multiple of
  30 degrees ([sweep](#how-large-a-fault-has-to-be)). Active and reactive
  power swapped, or a tap changer on the wrong side, are not seen at all.
- **The measurement needed two corrections**, and the second came from
  outside. The first run on unseen healthy networks showed false alarms the
  development networks had not. Then an independent review found that the
  scoring was unfair to `pandapower.diagnostic` in both directions and that
  pudiag was credited for wrong remedies. The headline went from "85 %
  against 42 to 50 %" to "74 % against 50 %" for the row, "78 % against
  69 %" at any level ([history](#the-three-runs)).
- The fault classes were written by the author of the rules, their sizes are
  fixed, and no network that a user actually got stuck on was tested.

Recommendation: a candidate for a signature feature, with a narrower claim
than first written: *when a power flow fails, say where and why, and try the
fix*. That is the part existing tools do not have (not one exception message
of `runpp` named an element), the part the engine is best placed to do, and
the part the numbers support. It needs things from the compile and solve
layers that are cheaper to build in from M1 than to retrofit
([list](#what-it-means-for-the-engine)). The decision is taken at the end of
M2 with the other prototypes.

## What the prototype does

`pudiag.diagnose(net)` takes a pandapower network and returns a list of
diagnostics. A diagnostic is data: a code, the table cell it points at, the
evidence, a likely cause, proposed fixes, a severity. `report.to_text()`
renders the list in the style of a compiler, `report.to_json()` for programs.
One of the outputs in [`results/samples/`](results/samples/), shortened:

```text
error[PU0240]: load is 380 times the median of its peers
  --> load[10].p_mw = 14000 MW   (bus 13, 138 kV)
   |
   = evidence: the other 96 loads at 138 kV: median 36.9 MVA, largest 299 MVA; this one is 380 times the median
   = evidence: with this one element out of service: power flow converges in 3 steps, voltages 0.943 to 1.050 p.u.
   = likely cause: a factor of this size against its peers suggests a unit slip: kilowatts entered as megawatts
   = help: divide by 1000, if the value was meant in kW   [verified: power flow converges in 3 steps, voltages 0.943 to 1.050 p.u.]
           net.load.at[10, "p_mw"] = 14.0
           net.load.at[10, "q_mvar"] = 1.0
```

For the same network `pandapower.runpp` says `LoadflowNotConverged: Power Flow
nr did not converge after 10 iterations!`, and `pandapower.diagnostic` prints
about 70 lines of which one is to the point ("overload found: Power flow
converges with load scaled down to 0.1 percent"); it does not name the load.

Findings come from three sources.

1. **Data checks that compare an element with its own network**: peers at
   the same voltage level (a value has to be 100 times their median and 5
   times the largest of them), the rating of the branches that feed a bus
   against what has to cross them, the standard type the element refers to,
   the transformer's rated voltages against its buses. Ratings that are all
   nines (99999, 9900, 99.999) are read as "no rating".
2. **Vector-group bookkeeping.** Transformer shifts that are multiples of 30
   degrees are summed along a spanning tree; what is left over around a
   closed loop, between two external grids, or across an open switch is a
   finding. The last one is the check before closing a ring: the power flow
   does not notice it while the switch is open.
3. **The solver.** If the power flow fails: a continuation in the load level
   from the no-load state says up to what share of the specified injections
   a solution is found; the branch across which the voltage magnitude drops
   most at that point says where; taking the largest injections out of
   service one at a time says whether a single element is to blame. If it
   converges to voltages outside 0.8 to 1.2 p.u., that is an error, not a
   result.

**Severity.** An error is data that cannot be right, or a finding that a
second signal confirms. A warning is unusual enough to be looked at. A note is
true but weak as evidence. Notes do not count as findings in the evaluation.

**Fixes are tried.** Every proposed fix is applied to a copy of the network
and the power flow is run again with perunit's Newton kernel under the
caller's own iteration limit and tolerance. A fix is `verified` if the power
flow, which failed or gave implausible voltages before, then converges to
plausible ones without leaving more buses unsupplied; `tried, did not help`
if not; `tried, not conclusive` if the power flow converged before as well. A
finding whose fix decides between failing and solving becomes an error, and
what the solver saw becomes a note once such a finding accounts for it.
`verified` says that the symptom goes away, not that the value is right: in
the third run 136 of 168 verified fixes restored the value of the healthy
network; the others set a setpoint to 1.0 p.u. or a tap to its end position.

**What the caller sees comes first.** The statement about the power flow is
what the caller's own `runpp` does. The solver evidence rests on the
constant-power problem pandapower hands to its Newton kernel; where pandapower
models more inside its iteration (voltage-dependent loads, SVC and other
FACTS, reactive limits, a distributed slack), or where the two disagree, the
evidence is withheld and the report says so (PU0405).

| Code | Finding |
|---|---|
| PU0101 to PU0104 | no reference; section cut off from every external grid (with the switches and branches that would reconnect it); bus-bus switch across voltage levels; reference to a bus, line or transformer that does not exist |
| PU0201 to PU0207 | line without reactance, negative resistance, length or impedance far beyond its peers (notes), negative reactance (note), impossible or unusual transformer short-circuit data |
| PU0208 to PU0215 | transformer the wrong way round, rated voltage against bus voltage, tap position out of range, line charging power far beyond the line's rating, missing value, values that differ from the element's standard type, lone negative load (note) |
| PU0220, PU0221, PU0230, PU0231 | voltage setpoint far from 1 p.u. (or in kV), two setpoints at one node, bus nominal voltage against its lines |
| PU0240, PU0241, PU0242 | injection beyond what can reach its bus, or far beyond its peers (note); a whole table beyond the ratings; a transformer or line rated far below what its bus needs |
| PU0301 to PU0304 | vector groups that do not close around a loop, between external grids, with a flat start, across open switches |
| PU0400 to PU0405 | what the solver found: the share of the injections up to which a solution exists and where the voltage gives way, the one element without which it solves, no acceptable state even without load, a solution that is not reached within the iteration limit; evidence withheld |
| PU0501 | converged to voltages outside 0.8 to 1.2 p.u. |
| PU0900 | a check that could not be applied to the data (note) |

## Method

**Tools compared**, on the same broken network: what `pandapower.runpp(net)`
says; `pandapower.diagnostic(net)`; `pudiag.diagnose(net)`. pandapower 3.5.6.

**Faults.** Each case is one fault with known ground truth: the table, row and
column a perfect diagnosis would name.

- 30 hand-written scenarios on `case118` and `mv_oberrhein`
  ([`scenarios.py`](scenarios.py)), written to characterise
  `pandapower.diagnostic` before the prototype existed. The rules were
  developed against these.
- Random faults ([`faults.py`](faults.py)): 30 fault classes on 7 networks
  (`mv_oberrhein`, `case118`, `example_multivoltage`, CIGRE MV with
  generation, `case300`, `case_illinois200`, `case1354pegase`), three draws
  per class and network (one on `case1354pegase`). What is random is the
  element. The size of a fault is fixed per class and chosen large (x1000,
  a setpoint of 1.3 p.u., a shift of 30 degrees or more). Five classes do not
  depend on the draw at all, and on small networks two draws often hit the
  same element: 523 cases are 424 distinct faults, and only those are
  counted. Classes, networks and many of the exact faults were seen in
  earlier runs; new seeds do not make this an unseen test, only the row
  differs.
- A sweep over the size of the fault for four classes, 15 elements each.

**Healthy networks**, for false alarms: 47 from pandapower's library. Group A
(17) was looked at while the rules were first written; group B (30) was unseen
until the first run and has been seen since.

**Scoring**, the same three levels for both tools:

- *exact*: the row that was changed. For pudiag also *named*: the row is
  among the related elements of the finding, or in a fix that edits at most
  three rows (an island is located at its buses and the opened switch
  appears as the fix).
- *adjacent*: its bus, a branch at its bus, the section it cut off.
- *class*: the right table or kind of problem, no row ("overload: load",
  "no solution found beyond 45 % of the injections").

pudiag is judged by its first error or warning, in the order it prints them.
`pandapower.diagnostic` has no order; it is judged by the best level among
the entries of its result that are not in its result for the healthy network,
compared entry by entry (check, table, row, parameter). That is strict about
what is new and generous about volume: one hit among hundreds of rows counts.
A fault in an option of `runpp` (the flat start) is not applicable to it.
*Blames another element first* is counted for pudiag when its first finding
points at a specific row that is neither the changed one nor next to it.

## Results

Full tables: [`results/summary.md`](results/summary.md). Raw data:
[`results/results.json`](results/results.json).

### By class

n distinct faults; pudiag: first finding names the row (exact or named);
`pandapower.diagnostic`: exact / adjacent / class.

| pudiag ahead | n | pudiag | diagnostic |
|---|---:|---:|---|
| load x1000 | 19 | 19 | 0 / 0 / 16 |
| generator x1000 | 11 | 10 | 0 / 0 / 8 |
| static generator x1000 | 9 | 5 (4 more as a note) | 0 / 0 / 3 |
| setpoint in kV, or far off | 31 | 31 | 0 / 0 / 1 |
| two setpoints at one bus | 14 | 14 | 0 / 7 / 0 |
| bus nominal voltage | 19 | 19 | 0 / 19 / 0 |
| island (the opened switch or line) | 18 | 18 | 2 / 16 / 0 |
| tap beyond range | 6 | 6 | 0 / 0 / 0 |
| transformer shift | 17 | 11 | 2 / 0 / 0 |
| line length x1000 | 19 | 17 (2 more as a note) | 14 / 0 / 0 |
| line reactance zero | 19 | 19 | 15 / 0 / 0 |
| load x30 | 18 | 6 | 0 / 0 / 6 |

| about even | n | pudiag | diagnostic |
|---|---:|---:|---|
| dangling bus | 18 | 18 | 18 / 0 / 0 |
| NaN value | 19 | 19 | 19 / 0 / 0 |
| negative line resistance | 18 | 18 | 18 / 0 / 0 |
| no external grid | 7 | 7 | 7 / 0 / 0 |
| switch across voltage levels | 14 | 14 | 14 / 0 / 0 |
| transformer swapped | 15 | 15 | 15 / 0 / 0 |
| vkr larger than vk | 14 | 14 | 13 / 0 / 0 |
| all line capacitances x1000 | 6 | 6 | 5 / 0 / 0 |
| all loads x1000 | 7 | 5 (2 more at class level) | 6 / 0 / 0 |
| short-circuit voltage in p.u. | 16 | 8 | 6 / 0 / 0 |
| flat start (2 of the 4 converge anyway) | 4 | 2 | not applicable |

| pudiag behind, or both blind | n | pudiag | diagnostic |
|---|---:|---:|---|
| load sign flipped | 18 | 0 (18 as a note) | 18 / 0 / 0 |
| line r and x x1000 | 19 | 9 (9 more as a note) | 19 / 0 / 0 |
| transformer rating in kVA | 15 | 5 | 13 / 0 / 0 |
| all loads x3 | 7 | 0 (7 at class level) | 6 / 0 / 0 |
| tap changer on the other side | 8 | 0 | 2 / 0 / 0 |
| P and Q swapped | 19 | 0 | 0 / 0 / 0 |

`pandapower.diagnostic` is good at values that are invalid on their own (a
NaN, a negative resistance, a bus that does not exist, a value that differs
from the standard type) and it usually points next to a structural fault
(the bus with two controllers, the lines at a bus with the wrong voltage, the
section that is cut off). pudiag adds the faults that only show against the
rest of the network or in the solver: one load among a hundred, a setpoint in
kilovolts, the switch that would reconnect a section.

Six first findings of pudiag were a symptom and nothing more ("no solution
found beyond ..."): three transformer ratings in kVA, two loads x30, one
generator x1000.

### How large a fault has to be

[`results/sweep.md`](results/sweep.md): the same 15 elements at every size.

| load multiplied by | 2 | 5 | 10 | 30 | 100 | 300 | 1000 |
|---|---:|---:|---:|---:|---:|---:|---:|
| shows in `runpp` (raises, NaN, implausible), of 15 | 1 | 2 | 3 | 9 | 13 | 15 | 15 |
| pudiag's first finding names the load | 0 | 0 | 0 | 4 | 11 | 15 | 15 |

| line length multiplied by | 2 | 5 | 10 | 30 | 100 | 300 | 1000 |
|---|---:|---:|---:|---:|---:|---:|---:|
| shows in `runpp`, of 15 | 3 | 3 | 4 | 6 | 8 | 10 | 13 |
| first finding names the line | 0 | 3 | 4 | 3 | 5 | 8 | 13 |
| named in a note only | 0 | 0 | 0 | 0 | 5 | 7 | 2 |

| voltage setpoint, p.u. | 1.08 | 1.12 | 1.16 | 1.19 | 1.22 | 1.3 | 1.5 |
|---|---:|---:|---:|---:|---:|---:|---:|
| first finding names the controller, of 15 | 0 | 0 | 13 | 10 | 15 | 15 | 15 |

| transformer shift changed by, degrees | 5 | 10 | 15 | 30 | 150 |
|---|---:|---:|---:|---:|---:|
| first finding names the transformer, of 15 | 5 | 5 | 5 | 9 | 9 |

Small shifts are found only through the standard type (5 of the 15
transformers have one); 1.08 and 1.12 p.u. are ordinary setpoints and rightly
raise nothing.

### Healthy networks

37 of 47 library networks raise no error or warning (`pandapower.diagnostic`
reports nothing on 14). The other ten:

| network | finding | verdict |
|---|---|---|
| `case57`, `case1888rte`, `case2848rte`, `case3120sp` | PU0501, converged to implausible voltages | right: pandapower's copy differs from the MATPOWER original by 0.22 to 0.46 p.u. ([below](#side-finding-pandapowers-copies-of-matpower-cases)) |
| `case6470rte`, `case6495rte`, `case6515rte` | PU0501, lowest voltage 0.56 p.u. | true of the data: MATPOWER's own solution has those buses at 0.56 p.u. Not a defect of the copy |
| the RTE cases and `case145` | PU0220 (warning), setpoints of 0.848 and 1.153 to 1.171 p.u. | as published; unusual, not wrong |
| `GBnetwork` | PU0501 | not checked: no original in the MATPOWER distribution |
| `case11_iwamoto` | PU0403, Newton finds no acceptable state even without load | `runpp` fails on it too; the finding says no more than that the undamped iteration fails. Not a diagnosis |
| `case145` | PU0501, one bus at 1.21 p.u. | false alarm: that voltage is in MATPOWER's solution as well |

Library networks are homogeneous. The reviewer built 31 small networks that
are legitimate and unusual (one large customer among households, a long
overhead line among cables, a battery behind a thin cable, a generator
entered as a negative load, quadrature boosters, 10.5 kV equipment on a 10 kV
busbar, a DC link): 19 of them drew an error or warning that was false or
aimed at the wrong cell. After the corrections two of the 31 still raise a
finding, both now on the right cell: a line with zero reactance that solves
only with a flat start, and an external grid whose angle ignores the vector
group of a transformer. One library network outside the evaluation, a
worst-case LV feeder that converges to 0.79 p.u., draws PU0501: a false
alarm of the 0.8 p.u. band. These recipes were written against the rules as
they were and the rules were then corrected against them: a regression
result, not a rate. The honest estimate of false alarms on unfamiliar healthy
networks is still the first run's: 10 of 30 with an error, of which three
were right and three were true of the data.

### The three runs

| run | rules | scoring | random faults | pudiag: row named in the first finding | `pandapower.diagnostic` |
|---|---|---|---|---|---|
| 1, [`results/run1`](results/run1/) | frozen before the run | first version | 522 cases (413 distinct) | 448 (86 %) | 265 (51 %) named anywhere |
| 2, [`results/run2`](results/run2/) | revised on run 1's false alarms | plus "not named on the healthy network too", per row | 523 cases | 447 (85 %) | 264 (50 %), 222 (42 %) |
| 3, [`results/`](results/) | corrected after the review | same levels for both, new entries only, distinct faults | 424 distinct | 315 (74 %) | 212 of 420 (50 %); 288 (69 %) at any level |

What the review found in runs 1 and 2 (three reviewers, one lens each:
scoring, rules, code; they read the code and reran cases):

- The scorer of `pandapower.diagnostic` could not see results given as a
  bare `True` (`no_ext_grid`, the line capacitance check) or as rows in
  dictionary keys (deviation from the standard type), and the "not on the
  healthy network" correction discarded every transformer finding on
  `case118` and `case300`. It also gave no credit for the bus or the lines
  next to a fault, where pudiag got credit for related elements. The
  reviewer's corrected estimate for run 1 was 80 to 86 % against 53 to 67 %.
- pudiag was credited for wrong remedies. "Divide every load by 1000" made a
  network with a transformer rated in kVA converge, was marked verified and
  had its cause rewritten to match; every row touched by that fix counted as
  named; taking an element out of service counted as a verified fix. A fix
  that changed nothing was verified because the trial was given 20 Newton
  steps and the base case 10. Bringing back one of two external grids was
  verified while 109 buses stayed dark.
- Voltage-dependent loads and SVC are applied by pandapower inside its
  iteration, after the point where the problem is taken: pudiag reported
  voltages pandapower does not compute.
- Peer comparison alone raised warnings with "kilowatts entered as
  megawatts" on ordinary large customers.
- Reports with islands could not be serialised to JSON, and 18 kinds of
  unusual but valid input raised exceptions.

All of these are corrected in the third run and covered by tests. The drop
from 85 % to 74 % has three sources: weak evidence is a note now (33 faults
are named in a note only), a fix that rewrites a table and a symptom with an
accepted code no longer count as naming a row, and repeated faults are
counted once.

Still open from the review:

- The corrected code has not been reviewed again.
- A phase-shifting transformer between different voltage levels whose angle
  is a multiple of 30 degrees is taken for a vector group.
- Where two transformers disagree and neither has a standard type or a
  sibling, the finding is located at the first; both are named.
- Injections other than load, sgen, gen and storage (ward, DC line) are
  outside the failure analysis.
- Input that pandapower itself rejects late (a string in a numeric column,
  duplicate indices) is reported as a note that a check could not run, not
  as a diagnosis of the cell.
- The command-line tool uses exit code 1 for findings and for its own
  errors alike.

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

[`upstream_cases.py`](upstream_cases.py) repeats this for 25 cases of
pandapower's library whose originals were taken from the MATPOWER
distribution ([table](results/upstream_cases.md)); one of them, `case33bw`,
is skipped because its file converts units in code. Largest difference in
voltage magnitude between pandapower's copy, solved by pandapower, and the
original:

| | cases | difference as shipped | after moving the tap changers to MATPOWER's from-bus | after also modelling negative `i0_percent` as line charging |
|---|---|---|---|---|
| agree | `case4gs`, `case5`, `case6ww`, `case14`, `case30`, `case_ieee30`, `case39`, `case89pegase`, `case1354pegase`, `case2869pegase` | below 1e-9 | | |
| tap changers at the other bus | `case57`, `case24_ieee_rts`, `case9241pegase` | 0.22, 0.039, 0.054 | below 1e-10 | |
| | `case1888rte`, `case2848rte`, `case3120sp` | 0.46, 0.27, 0.26 | about 1e-4 | 4e-5, 5e-5, 3e-6 |
| both | `case300` | 0.11 | 0.021 | 4e-5 |
| sign of `i0_percent` | `case118`, `case145` | 0.014, 0.013 | unchanged | below 1e-10 |
| differ for a reason not identified here | `case9`, `case_illinois200` | 0.040, 0.028 | unchanged | unchanged |
| agree to within 1e-3 | `case6470rte`, `case6495rte`, `case6515rte` | 8e-4 | unchanged | about 1e-4 |

Two causes, both known upstream:

- **The side of the tap changer.** e2nIEE/pandapower#3185 ("from_ppc /
  from_mpc apply the tap ratio and phase shift to the wrong winding when the
  ppc FROM bus is the LV bus") is open, with open pull requests #3186 and
  #3295.
- **The sign of `i0_percent`** (found while building the compile layer in M1,
  see the [M1 report](../../docs/reports/M1.md)). pandapower's MATPOWER
  converter writes a negative no-load current for the line charging of a
  branch that joins two voltage levels, and pandapower's power flow does not
  apply the sign: the charging acts as an inductance. e2nIEE/pandapower#3110
  ("`case118()` / `case300()` reference networks still ship transformers with
  a sign-invalid `i0_percent`") is open.

(Both as of 2026-11-30; titles read through the search API, not the
discussions.) Neither is a discovery of this project. What is added here is
the list of library networks each one affects, by how much, and that a
diagnostic which treats "converged to 0.72 p.u." as an error surfaces four of
the seven tap cases without anyone looking for them. The other deviations
stay within 0.8 to 1.2 p.u., where that check has nothing to see.

Two consequences for this project:

- The conformance reference of M0 compares perunit with pandapower on
  pandapower's own data, which is self-consistent and unaffected.
- A MATPOWER reader of our own has to be checked against MATPOWER's model,
  not against pandapower's converted copies. `upstream_cases.py` contains a
  small independent implementation of that model for the purpose.

## Limits

- Python, on pandapower's data model. The numeric problem is taken from
  pandapower by replacing its Newton kernel for the duration of a call: not
  a public interface, not safe for concurrent calls, pinned to 3.5.6.
- Balanced AC power flow with constant-power injections. Where pandapower
  models more, the solver evidence is withheld; no checks for controllers,
  reactive limits, asymmetric elements.
- The fault classes and the rules have one author, the sizes of the faults
  are fixed and large, and classes and networks were seen before the last
  run. No network that a user actually got stuck on was tested.
- No healthy network of pandapower's library is unseen any more.
- Bands remain: 0.8 to 1.2 p.u. for a plausible result, 0.85 to 1.15 p.u. for
  a setpoint, 100 times the median and 5 times the largest peer for a note.
- In radial operation a wrong vector group is seen only through the standard
  type, a sibling transformer or an open ring switch; a wrong angle on a
  phase-shifting transformer is not seen.
- The comparison with the standard type helps only where elements were
  created from one: on `mv_oberrhein`, `example_multivoltage` and the CIGRE
  network, not on the converted MATPOWER cases.
- The continuation scales all injections together in steps that are halved
  on failure, down to 1/8192. It is not a predictor-corrector continuation
  power flow, and where Newton stops it cannot tell a missing solution from
  an iteration that fails to find one. perunit's kernel has no step control
  yet; `case11_iwamoto` shows what that costs.
- A fix is verified against convergence, a voltage band and the number of
  supplied buses, nothing more.
- A diagnosis costs about as much as pandapower's (median 0.6 s against
  0.5 s per broken network); nothing here is fast.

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
| Whose problem | Anyone who builds or imports a network. `runpp` either raises without naming an element (248 of 248 exceptions in the third run) or returns normally with a section missing, a setpoint in kV, or voltages of 0.72 p.u. |
| What exists | Rule lists with fixed bands (pandapower, Power Grid Model); pandapower's is good at values that are invalid on their own. Not: evidence from the solver, fixes that were tried, an order of findings. |
| Can it be shown | Yes, with injected faults and ground truth. The lesson of this prototype is how: both tools at the same levels, only what is new against the healthy network, distinct faults, a sweep over the size, healthy networks nobody tuned on, and a reviewer who did not write the rules. |
| Can it be built | The prototype is about 2 100 lines of Python. In the engine it needs things the layers have to provide from M1 on, listed below. |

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
4. **The problem that is analysed is the problem that is solved.** The
   prototype had to withhold its evidence wherever pandapower models
   something inside its iteration. In the engine, voltage-dependent loads,
   limits and controls are part of the numeric contract, or the diagnosis
   cannot cover them.
5. **Cheap what-if solves.** Verifying a fix or removing a candidate is a
   re-solve after a small edit: the same need as N-1 and scenarios (M3), so
   the batch layer should carry both.
6. **One diagnostic type across layers**: code, location in the user's
   tables, evidence, fixes, and a severity that separates what cannot be
   right from what is merely unusual. The API layer renders it; no layer
   formats text.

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
python evaluate.py run && python evaluate.py report && python evaluate.py sweep && python evaluate.py samples
```

```bash
python upstream_cases.py /path/to/matpower/data > results/upstream_cases.md
```

```bash
python -m pudiag path/to/pandapower_network.json
```

The evaluation takes about five minutes on four cores, the sweep one more.
Runs 1 and 2 are kept as data with the scoring they had; their code is in the
history of this branch.

## Files

| | |
|---|---|
| `pudiag/model.py` | diagnostics as data; text and JSON rendering |
| `pudiag/network.py` | the numeric problem as pandapower builds it, the caller's own `runpp`, the kernel call, trial edits |
| `pudiag/checks.py` | data checks and vector-group bookkeeping |
| `pudiag/evidence.py` | continuation, weakest buses, steepest branch, culprit by removal |
| `pudiag/__init__.py` | `diagnose`: order of work, verification of fixes, one cause one finding |
| `scenarios.py`, `faults.py` | hand-written scenarios; random fault injection with ground truth; sweeps |
| `evaluate.py` | the three-way comparison, the scoring and the tables |
| `upstream_cases.py` | pandapower's library copies of MATPOWER cases against the originals |
| `test_pudiag.py` | 41 checks of the prototype against itself, 8 of them counterexamples from the review |
| `results/` | third run: `results.json`, `summary.md`, `sweep.md`; `run1/`, `run2/`: the earlier runs; `samples/`: the three tools side by side; `upstream_cases.md` |
