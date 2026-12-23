# S report: unbalanced faults by sequence networks

- Date: 2026-12-18
- Branch: `claude/nifty-keller-y1e5db`
- Decisions behind it: [ADR-0010](../adr/0010-extension-tables.md)
  (tables of perunit's own), [ADR-0005, amendment 4](../adr/0005-numeric-contract-v1.md)
  (three sequence networks in the numeric contract); scope "steady-state
  phasors only", set by the project lead
- Standard: IEC 60909-0:2016, the equivalent voltage source at the fault
  location, with symmetrical components
- Compared against: `pandapower.shortcircuit.calc_sc`, pandapower 3.5.6,
  and hand calculation

## Summary

- `perunit.calc_sc(net, fault="1ph" | "2ph" | "2ph-g")` computes
  line-to-earth, line-to-line and line-to-line-to-earth faults at every
  bus or at given buses: `I"k`, the currents of the three lines, the
  current into earth, `ip`, `Ith`, the positive- and zero-sequence
  impedance at the fault. For a fault at one bus also, in every line and
  transformer and at each end, the currents of the three lines, `3 I0`,
  `I1`, `I2` with their angles; the current in every earthing; the
  voltages of the three lines and of the three sequences at every bus.
- **Equal to pandapower where pandapower has the quantity**: the currents
  and impedances at the buses on 150 random networks and 56 situations
  built for it (largest relative difference 6.1e-12), the
  positive-sequence currents of the branches on 46 random networks.
- **Checked without pandapower where it has none**: line-to-line-to-earth
  faults, earthing transformers, the currents of the three lines behind
  transformers, angles, voltages, the capacitive earth-fault current. By
  hand calculation and, for two of them, by an equivalent that pandapower
  can calculate.
- **No value comes from a third program or from the standard's worked
  examples.** This is the main gap, and it is larger than in M2S, which
  had PowerFactory's values for one network.
  *Since 2026-12-22 the values that pandapower's test file quotes for
  line-to-line and line-to-earth faults in the network of IEC TR 60909-4
  are compared: see the [G report](G.md). They are not shown to be a
  third program's (corrected 2026-12-23): the file names no source for
  them; those for line-to-line faults are pandapower's own output,
  rounded or cut off to the digits quoted (29 and 1 of the 30), and so,
  rounded, are the line-to-earth currents but for the two behind the
  100 ohm at a neutral. The same holds for what M2S had: its values
  are in lists named `_pf`, and pandapower gives them too. The standard's
  worked examples were still not at hand.*
- **Seven deliberate differences** from pandapower, measured below.
- **An independent review** found no wrong current, angle or voltage for
  data that are consistent, by hand calculation of 132 cases of its own
  and about 800 random networks. It found that inconsistent data were
  accepted in silence (a phase shift that contradicts the vector group),
  which is fixed, and four more places where perunit and pandapower agree
  and the standard is doubted. See [Review](#review).

## What was built

| Layer | What |
|---|---|
| Model, reader | Zero-sequence columns with pandapower's names: lines `r0_ohm_per_km`, `x0_ohm_per_km`, `c0_nf_per_km`, `g0_us_per_km`; transformers `vector_group`, `vk0_percent`, `vkr0_percent`, `mag0_percent`, `mag0_rx`, `si0_hv_partial`, `rn_ohm`, `xn_ohm`; feeders `x0x_max`, `r0x0_max` and `_min`. The table `earthing` of perunit's own (ADR-0010): earthing transformers at buses and what lies between the neutral of a generator and earth, each with a `closed` column for its disconnector |
| Compile | `perunit_compile::sequence::compile_sequence`: three admittance matrices; for every row whether zero-sequence current returns through an earthed neutral, through capacitances only, or not at all; the angle of the vector groups per row. `perunit_compile::sequence_results`: the result tables |
| Contract | `SequenceFaultProblem`, `FaultKind` (ADR-0005, amendment 4) |
| Solve | `perunit_solve::fault::solve_unbalanced`: the sequence currents of the three kinds of fault, the impedances seen, the columns of the three impedance matrices |
| Python | `perunit.calc_sc(fault=...)`; tables `res_bus_sc`, `res_line_sc`, `res_trafo_sc`, `res_earthing_sc`, `res_bus_v_sc` |

How the zero sequence is modelled:

- **Lines**: series impedance and capacitance. The capacitance is in the
  matrix, so a line-to-earth fault in a network with an isolated neutral
  is the capacitive earth-fault current, with no special case.
- **Two-winding transformers** by vector group: YNd and Dyn as a shunt at
  the earthed side; YNy and Yyn as a shunt through the magnetising
  impedance; YNyn as a T; ZN at the high-voltage side as a shunt. A
  neutral impedance counts three times. `K_T` applies as in the positive
  sequence.
- **Feeders**: `X0 = x0x X1`, `R0 = r0x0 X0`; an infinite `x0x` is a
  feeder with an isolated neutral.
- **Generators**: isolated unless a row of `earthing` names them; then
  their zero-sequence impedance (with `K_G`) and three times what lies
  between neutral and earth (without).
- **Open**: loads, shunts, motors, static generators, ward equivalents.
- **A part of the network that nothing joins to earth has no rows** in the
  zero-sequence matrix. Its impedance is infinite; nothing is made regular
  with small numbers.
- **Vector groups are not in the matrices.** The angle by which each row's
  positive sequence is turned is kept beside them and applied when the
  currents and voltages of the three lines are written; the negative
  sequence is turned the other way.
- **The fault impedance** is in every faulted line, so in each sequence
  network, as pandapower has it.
- **Negative sequence equals positive sequence**: the model has no
  negative-sequence reactance of machines.

## Where perunit differs from pandapower, on purpose

Measured on the random networks with the difference switched on
(`random_net(seed, what)`), 150 networks each in a run for this report;
the test suite pins 30 of them.

| Difference | Why | Networks that differ | Largest relative difference |
|---|---|---|---|
| Missing zero-sequence data are an error that names element and column. pandapower takes the positive-sequence `vk` where `vk0_percent` is zero throughout, and gives every generator the admittance `1 / (1e3 + 1e3j)` *(measured 2026-12-23: per unit on 1 MVA and the nominal voltage of the bus, an impedance of `Un² · 1000 (1 + j)` ohm to earth, 400 kilohm (1 + j) at 20 kV; not where a feeder is at the generator's bus: [G report](G.md))* | a default nobody chose is a result nobody can vouch for | — | — |
| The neutral impedance of a YNyn transformer is at the high-voltage neutral. pandapower adds it to the short-circuit impedance and splits the sum by `si0_hv_partial` | one column cannot describe two neutrals; decided by the project lead, 2026-12-18 | 5 | 0.40 (`rk0_ohm`) |
| An earthed zigzag at a high-voltage side is referred with the ratio of that side; pandapower uses the other side's | it is connected there | 27 with the side rated 5 % off nominal | 0.09 (`rk0_ohm`) |
| A feeder with an isolated neutral (`x0x = inf`) is calculated | pandapower fails with NaN in its matrix | all with `"1ph"` | — |
| The branch tables hold the currents of the three lines, `3 I0`, `I1`, `I2`. pandapower writes one current per end: the positive-sequence current times 3 (`"1ph"`) or sqrt(3) (`"2ph"`) | that is the current of no line once the zero sequence spreads differently from the positive one or a delta winding lies between: for a line-to-earth fault behind Dyn it gives sqrt(3) times the current of the two lines that carry any | all | — |
| A `shift_degree` that contradicts `vector_group` is refused for an unbalanced fault: the clock number if the group has one, odd or even multiples of 30 degrees by the connections, 0 or 180 degrees between two earthed stars. pandapower reads neither for this | the currents of the lines behind the transformer follow it, and pandapower's default of 0 with a group such as Dyn5 gives currents of `2/3 : 1/3 : 1/3` where `1/sqrt(3) : 1/sqrt(3) : 0` flow (found by the review) | — | — |
| `ip_ka`, `ith_ka` of a line-to-earth fault are written; pandapower leaves them NaN at the bus | see [Open against the standard](#open-against-the-standard) | all with `"1ph"` | — |

Not a difference in a result, but in what is offered: `fault="2ph-g"`,
`res_earthing_sc`, `res_bus_v_sc` and the `earthing` table are not in
pandapower.

## What it does not do

- **Converters in unbalanced faults.** Static generators that are sources
  of current are left out, with a warning. See the next section.
- **Three-winding transformers and impedance elements**: refused by name
  as soon as the fault is unbalanced, also for a line-to-line fault,
  which reads no other zero-sequence data and would not need theirs.
  *No longer so since 2026-12-22: see the
  [addendum](#addendum-three-winding-transformers-and-impedance-elements-in-the-zero-sequence).*
- **Autotransformers** (`YNa0`): not a vector group here.
- **An impedance between the joint of a line-to-line-to-earth fault and
  earth.** The fault impedance is in each faulted line; for a
  line-to-line fault the lines are joined through twice the value.
- **An earthed zigzag at a low-voltage side**: refused.
- **The mutual coupling of the zero sequences of parallel lines.** On a
  double-circuit line the zero-sequence impedance of each circuit and the
  split of `3 I0` between them are wrong by what the coupling is; a
  directional or distance earth-fault setting must not be taken from here
  for such lines.
- **Voltages where a transformer is off its nominal ratio** (`res_bus_v_sc`
  is NaN then, as the voltages of three-phase faults are), and the
  zero-sequence and line voltages where the neutral floats without any
  capacitance.
- **Arc suppression coils by tuning.** A coil can be given as `xn_ohm` of
  an earthing; the residual current then depends on a difference of two
  large numbers and on losses and harmonics that the data do not hold.
- **Faults elsewhere than at a bus, simultaneous faults, open conductors.**
- **Power station units, the breaking current, near-to-generator decay**:
  as in M2S.
  *Power station units are calculated since 2026-12-22: see the
  [G report](G.md).*

## Limits of the method, whatever the implementation

- **Converters.** For an unbalanced fault the standard's source of
  positive-sequence current says nothing about what a converter feeds
  into the negative sequence; that is control and grid code, and it
  decides whether negative-sequence and directional elements work. In a
  network fed mainly by converters the currents here are those of the
  feeders, machines and earthing alone.
- **The voltages are those of the method.** Every bus has the voltage
  factor of the faulted bus before the fault, and no load flows. An
  earth-fault factor or a temporary overvoltage read from `res_bus_v_sc`
  carries the factor `c`.
- **The currents in branches are those the fault draws.** Load and the
  charging current before the fault are not in them.
- **Small earth-fault currents** (isolated and resonant-earthed networks)
  are the difference between what the method neglects and what it keeps:
  the capacitance of everything that is not a line in the model (busbars,
  machines, surge capacitors, cables given as impedances) is missing from
  the current.
- **`X2 = Xd''`** for synchronous machines.

## Evidence

Random networks are those of `python/tests/random_sequence_networks.py`:
110, 20 and 0.4 kV, a 20 kV tree with loops, one or two feeding
transformers, eleven vector groups drawn per transformer, neutral
impedances, motors, an asynchronous generator, switches, lines out of
service; fault, case, fault impedance and the method of the peak factor
drawn with the network.

| Quantity | Compared with | Networks | Result |
|---|---|---|---|
| `ikss_ka`, `rk_ohm`, `xk_ohm`, `rk0_ohm`, `xk0_ohm`, `skss_mw`, `ip_ka`, `ith_ka` at every bus, `"1ph"` and `"2ph"` | pandapower | 150 random; 56 combinations on a network built for it | equal; largest relative difference 6.1e-12 |
| Positive-sequence current at both ends of every line and transformer | pandapower's branch currents, which are that current times 3 or sqrt(3) | 46 of 60 random (pandapower fails on 14) | equal to 1e-8 |
| The zero-sequence admittances as formulas | pandapower's `rk0_ohm`, `xk0_ohm` (`validation/zero_sequence_model.py`) | seven vector groups, both cases, with and without neutral resistor | 1e-14, the two differences above apart |
| Currents of the three lines and `3 I0` in branches; the turn of vector groups | hand calculation | Dyn: line-to-earth (two lines at `1/sqrt(3)`), line-to-line (`1 : 1 : 2`), line-to-line-to-earth; Dyn1, Dyn5, Dyn11: which two lines and in which sense, by ampere-turns per limb | equal to 1e-9 |
| `"2ph-g"`: currents of the three lines, current into earth | the formulas of symmetrical components in the test, fed with the impedances of the `"1ph"` result and the source voltage of the `"2ph"` result; `I"kE2E = sqrt(3) c Un / abs(Z1 + 2 Z0)` | 60 random, every bus | equal to 1e-9 |
| A row of `earthing` at a bus | pandapower with a YNd transformer to an empty bus in its place | 40 random, both cases | equal to 1e-8 |
| The division of an earth-fault current between a neutral resistor and the capacitance of a cable; `res_earthing_sc` | hand calculation | a 35 kV station, 6 ohm earthing transformer with 50.5 ohm | equal to 1e-9 |
| Capacitive earth-fault current of an isolated network | `sqrt(3) c Un omega C0` | two built for it | within 1 % (the estimate neglects the series impedances) |
| Voltages: sound lines `a^2 E - I0 (Z0 - Z1)`, `U = R I` across a fault resistance, neutral of an isolated network at `c`, sound lines at `sqrt(3) c` | hand calculation | three built for it | 1e-9; the isolated network within 1 % |
| Angles: current against source voltage; `3 I0` against `-U0` at the head of a line by the angle of the zero-sequence impedance behind | hand calculation | one built for it | 1e-9, 1e-6 degrees |
| Limits of the solver: equal sequence impedances give the three-phase current; no way back gives no current to earth | by construction | unit tests | exact |
| A power flow and a three-phase fault with and without all the new data | each other | Rust and Python | identical |

*Added 2026-12-23: `ith_ka` in the first row is compared with
pandapower's put right for the differences 14 and 15 of the
[M2S report](M2S.md#where-perunit-differs-from-pandapower-on-purpose)
since that day (`python/tests/thermal_current.py`): under method B and
above a peak factor of 1.99 perunit's thermal current is its own, for a
line-to-line fault as for a three-phase one. For a line-to-earth fault
pandapower writes none; perunit's is pinned by the formula in
`python/tests/test_thermal_current.py` and `tests/thermal_current.rs`.*

Tests: `python/tests/test_calc_sc_unbalanced.py` (70),
`tests/sequence_results.rs` (9), `tests/sequence_faults.rs` (3), unit
tests in `perunit-compile` (`sequence`, `earthing`) and `perunit-solve`
(`fault`). `cargo xtask check` passes; the Python suite without
`python/tests/study` has 246 tests and passes. Not run: `python/tests/study`,
which needs two other repositories, and the extras of
`cargo xtask check --all` (KLU, reference drift, licences, MSRV).

What the evidence does not cover:

- **Nothing from outside pandapower and arithmetic**, as said above. The
  comparison with pandapower shows that the same model was built twice,
  not that the model is the standard's. pandapower's test suite holds
  PowerFactory's values for the network of IEC TR 60909-4 with unbalanced
  faults; that network has three-winding transformers and power station
  units, which perunit refuses.
  *No longer so since 2026-12-22: that network runs, and the values
  quoted for its line-to-line and line-to-earth faults are compared in
  the [G report](G.md). The file does not say that they are
  PowerFactory's, and most of them are pandapower's own output: see
  there.*
- **A row of `earthing` at a generator**: unit tests of the admittance
  only.
- **In the test suite**: a row of `earthing` at a generator, the split of
  `3 I0` over parallel paths, and synchronous generators are not there
  beyond unit tests. The reviewer calculated all three by hand (below);
  those scripts are not in the repository.
- **Zigzag windings** beyond the comparison with pandapower.
- **The hand calculations in the repository were made by the author of
  the code**; those of the review by the reviewer, independent of both.

## Open against the standard

Neither the author nor the reviewer had the text of the standard.

1. **`ip` and `Ith` of unbalanced faults with the factors `kappa` and `m`
   of the three-phase fault.** The author recalls that clause 8 allows the
   same `kappa`; pandapower does it for `"2ph"` and writes nothing for
   `"1ph"`.
2. **The voltage factor of a line-to-earth fault.** `c` is that of the
   faulted bus, as for three-phase faults. For low-voltage networks the
   lowest line-to-earth current is the one that decides whether a
   protective device disconnects; whether the standard's `c_min` and
   conductor temperature are all it asks for there was not checked.
3. **`K_T` on the zero-sequence impedance of a transformer and not on
   its neutral impedance**; `K_G` likewise for generators. As pandapower
   has it for transformers.
4. **The neutral impedance of a transformer with `parallel` above 1** is
   one impedance for all units, where every other value of the row is
   per unit. If each unit has its own resistor the earth-fault current
   here is about half of what flows. As in pandapower; found by the
   review. Give such transformers as rows of their own.
5. **`m = 0` for the thermal equivalent current where `kappa` exceeds
   1.99**, taken from pandapower with the three-phase calculation. The
   reviewer is confident that the standard's formula tends to 2 there,
   not to 0: with method B and `R/X` below about 0.1 `ith_ka` equals
   `ikss_ka` and is too low, by 20 % in the reviewer's case at 0.1 s.
   This is in the three-phase results of M2S as well.
   *No longer so since 2026-12-23, by decision of the project lead: `m`
   follows the formula up to a factor of 2, and under method B it is
   found with the factor of `R/X` at the fault, without the 1.15, for
   every kind of fault. These are the differences 14 and 15 of the
   [M2S report](M2S.md#where-perunit-differs-from-pandapower-on-purpose);
   what is open about method B now is row 8 of its
   [Open against the standard](M2S.md#open-against-the-standard).*
6. **The capacitive earth-fault current is not a result of IEC 60909-0.**
   The reviewer recalls, without certainty, that earth faults in isolated
   and resonant-earthed networks are outside its scope. The current here
   has the voltage factor in it: 10 % above `sqrt(3) omega C0 Un` for
   the highest currents.
7. **The lowest currents scale the whole `r0_ohm_per_km`** by the
   conductor temperature, as pandapower does. The part of it that is the
   return through earth does not heat.
8. **The seven places of [M2S](M2S.md#open-against-the-standard)** carry
   over, since the positive sequence is that network.

## Review

One reviewer with the code, the means to run it against pandapower, and
no text of the standard; told to find wrong results first. The reviewer
derived expectations by its own scripts from symmetrical components, in
ohm, with its own formulas for `K_T`, `K_G` and the feeder.

Confirmed by the reviewer:

- **By hand, to 1e-6**: currents at the bus, the six phasors at both ends
  of every branch and the voltages at every bus, for Dyn at five phase
  shifts with the three kinds of fault, with and without neutral and
  fault impedance (60 cases); YNd at four phase shifts with a generator
  earthed through `earthing`, faults on both sides, with
  `res_earthing_sc` and the voltages behind the transformer (48); YNyn
  at 0 and 180 degrees with two parallel lines of different `Z0/Z1`,
  with the split of `3 I0` and the current in the neutral (24).
- **Kirchhoff's laws per sequence** at every bus and around every branch,
  from the result tables alone, on about 470 random networks of the
  reviewer's own with generators, several feeders, parallel transformers
  and switches: largest residual 5e-14.
- **Against pandapower** with the reviewer's own generator of networks:
  `"1ph"` and `"2ph"` equal on about 330 networks each.
- About 110 malformed inputs: a named error or NaN rows, no crash and no
  silent infinity. The figures of this report reproduce.

Found, and fixed before this report:

1. **A `shift_degree` that contradicts `vector_group` was accepted**, and
   the clock number of the group was not read. `"Dyn5"` with pandapower's
   default shift of 0 gave currents of `0.667 : 0.333 : 0.333` of the
   fault's before the transformer where `0.577 : 0.577 : 0` flow;
   `"YNyn0"` with 150 degrees gave a zero-sequence two-port that is not
   reciprocal. Now refused, see the differences above; tested with the
   pattern of Dyn1, Dyn5 and Dyn11 by ampere-turns.
2. **A line-to-line fault asked for all zero-sequence data.** It reads
   none now.
3. **What `r_fault_ohm` means for two faulted lines** was in the ADR and
   not in the docstring.
4. **The docstring** pointed to the M2S report for differences, and did
   not say that `Z2 = Z1`, where the neutral impedance of YNyn is, that
   a generator without a row in `earthing` is isolated, that tap
   positions are not read, and in which sense the current of an earthing
   is counted.
5. **Negative `r0_ohm_per_km`, `c0_nf_per_km`** were accepted.
6. **The voltages of the lines in a line-to-line fault** were NaN where
   the neutral floats, although the zero sequence has no part in them.

Found, and left:

- The four doubts under [Open against the standard](#open-against-the-standard),
  numbers 4 to 7.
- `net.earthing` without its `rn_ohm`, `xn_ohm` columns is an earthing
  without neutral impedance; NaN in them is an error. A table that lacks
  the column and a row that lacks the value are treated differently.
- `xn_ohm = inf` of a transformer is reported as "no series impedance".
- The comparison of branch currents skips every network on which
  pandapower raises, whatever it raises.
- No random network in the repository exercises phase shifts in branch
  results; the bus quantities that are compared do not depend on them.
  The reviewer's 132 cases do, and are not in the repository.

## For the project lead

- **A third program.** The cases that would say most, in this order: the
  35 kV line-to-earth fault of TR4 in off-grid operation behind the 50.5
  ohm earthing; a line-to-earth fault in a meshed network with the `3 I0`
  of every branch; a line-to-line-to-earth fault. Needed: the network
  data and PowerFactory's IEC 60909 results.
- **The text of the standard** for the points above; also whether GB/T
  15544.1 is identical to IEC 60909-0:2016 in these clauses, which is
  assumed and not checked.
- **What comes next in this line**, if anything: three-winding
  transformers in the zero sequence (they also stand between perunit and
  the network of IEC TR 60909-4); the coupling of parallel lines; what
  converters feed into the negative sequence (stage K4).

## Addendum: three-winding transformers and impedance elements in the zero sequence

- Date: 2026-12-22
- Branch: `claude/optimistic-brown-b78vx9`
- Decision behind it: [ADR-0010, amendment 1](../adr/0010-extension-tables.md#amendment-1-accepted-2026-12-22-the-neutral-of-a-winding-of-a-three-winding-transformer),
  accepted by the project lead on 2026-12-22 (a proposal when this
  addendum was written): the neutral of a winding of a three-winding
  transformer in the table `earthing`
- Compared against: `pandapower.shortcircuit.calc_sc`, pandapower 3.5.6,
  hand calculation, and pandapower's two-winding transformer as an
  equivalent
- Reviewed independently by two reviewers on 2026-12-22; what they found
  and what was done about it is under
  [Review of the addendum](#review-of-the-addendum)

What is above is the report as it was written on 2026-12-18 and is left
as it was. This section is what came after.

### What was built

`perunit.calc_sc(net, fault="1ph" | "2ph" | "2ph-g")` no longer refuses a
network with three-winding transformers or impedance elements.

| Layer | What |
|---|---|
| Model, reader | pandapower's columns: `trafo3w.vector_group`, `vk0_hv_percent`, `vkr0_hv_percent` and the same for `mv` and `lv`; `impedance.rft0_pu`, `xft0_pu`, `rtf0_pu`, `xtf0_pu`, `gf0_pu`, `bf0_pu`, `gt0_pu`, `bt0_pu`. Of perunit's own: the column `side` of `earthing` (amendment 1) |
| Compile | `models::zero_trafo3w`: the star of the three zero-sequence impedances, one two-port per winding. `sequence::compile_sequence`: its branches and what it joins to earth, the phase shifts of its windings, the impedance element. `earthing::winding_neutrals`: the rows of `earthing` for neutrals of windings. `sequence_results`: `res_trafo3w_sc` for unbalanced faults; the neutrals in `res_earthing_sc` |
| Contract, solve | nothing: the three matrices and the map of rows are what they were |
| Python | the tables of `calc_sc`; no new argument |

**The three-winding transformer.** The zero-sequence short-circuit
voltages of the three pairs of windings become the impedances of a star
exactly as the positive-sequence ones do: each pair on the smaller rating
of its two windings, brought to the rating of the high-voltage winding,
split into three, at the star point that the positive sequence has too.
`K_T` of each pair multiplies them, computed from the positive-sequence
values of the pair, for the highest currents only unless `kt_at_min` is
set. Then one rule per winding:

| Winding | What its impedance `Z` does |
|---|---|
| earthed star (`YN`) | `Z + 3 ZN` between the star point and its bus, behind the ratio of its rated voltage |
| delta (`D`) | `Z` between the star point and earth; nothing at its bus |
| star with an isolated neutral (`Y`) | nothing |

All 27 combinations of the three follow from it; there is no table of
vector groups. `ZN` is what a row of `earthing` puts between the neutral
and earth, in ohm at that winding, without `K_T`; with the disconnector of
the row open the winding is an isolated star. Without a row the neutral
is earthed solidly, as in pandapower.

Zero-sequence current flows only from an earthed star to another one or
to a delta. A transformer without that is open, none of its zero-sequence
data are asked for, and its star point has no row in the matrix, like
every part of the network that nothing joins to earth.

A vector group may carry the clock numbers of the second and the third
winding (`"YNyn0d5"`; a `0` after the first is read over). They are
checked against `shift_mv_degree` and `shift_lv_degree`, which are checked
in any case as `shift_degree` of a two-winding transformer is: odd or even
multiples of 30 degrees by the connections, 0 or 180 degrees between two
earthed stars, also between the second and the third winding. The
positive sequence behind a winding is turned by its angle and the
negative sequence the other way, as for two windings.

**The impedance element** is its positive-sequence model with the
zero-sequence columns in place of the others: a series impedance that may
differ by direction and an admittance to earth at either end. All eight
columns have to be there. pandapower needs the same eight for a
line-to-earth fault and stops with a `KeyError` without them; perunit
names the element and the column, and takes nothing from the positive
sequence in its place.

Its admittances to earth are a way back for zero-sequence current, as the
capacitances of lines are. `zero_path` = 1 in `res_bus_sc` therefore says
that no neutral is earthed in that part of the network and that the
current returns through the admittances to earth of lines and impedance
elements only. In a network of lines that is the capacitive earth-fault
current of the report above; an impedance element may have a conductance
or an inductive susceptance to earth (`gf0_pu`, a negative `bf0_pu`), and
the mark is the same.

**The tables.** `res_trafo3w_sc` has for each of the three sides what
`res_trafo_sc` has for two: the currents of the three lines, `3 I0`,
`I1`, `I2`, each with its angle, and `ikss_ka`, the largest current of a
line at any side. `res_earthing_sc` has, for a row that earths the
neutral of a winding, the current through the neutral (three times the
zero-sequence current of the winding) and the voltage across the
impedance. There is no table for impedance elements, as there is none
for three-phase faults.

### Evidence, case by case

The networks are of our own design: 110, 20 and 10 kV, each with a feeder
with zero-sequence data at the end of a line with zero-sequence data, and
between them a transformer of 63/40/25 MVA rated 115/21/10.5 kV
(`station`); the same transformer alone with feeders at its terminals
(`terminals`); and the random networks of the report above with one or
two three-winding transformers and one to three impedance elements added
(`random_net(seed, ("three windings", "impedances"))`).

| Case | Evidence | Result |
|---|---|---|
| The nine vector groups pandapower models (`ynyd`, `yndy`, `yynd`, `ydyn`, `ynynd`, `yndyn`, `yndd`, `ynyy`, `dynyn`) and one it leaves open (`dyd`) | pandapower: every column of `res_bus_sc` at every bus of `station`, `"1ph"` and `"2ph"`, both cases; for a fault at each bus the positive-sequence current at both ends of every line and at the three sides of the transformer against pandapower's branch currents | equal; largest relative difference 4.9e-15 at the buses |
| The same in larger networks | pandapower: 80 random networks with 118 three-winding transformers in 14 vector groups and 161 impedance elements, every bus (400 networks with 590 and 793 in a run for this report); the branch currents on 40 of them, of which pandapower fails on 6 | equal; largest relative difference 8.5e-11, on the 400 as well |
| All 27 combinations of `YN`, `Y`, `D` | a nodal calculation in ohm with four nodes, written out in the test (`by_hand`), with feeders at all three terminals, at the first only, and at the second and third only; both cases; the three kinds of fault. Where pandapower has the combination (17 of 27) that calculation is first shown to give pandapower's impedances | equal to 1e-9 |
| `Dyny`, `Dyyn` (not in pandapower) | pandapower's two-winding transformer in `Dyn` between the two windings, with the third at a bus with nothing else; and the nodal calculation | equal to 1e-9 (measured 3e-15) |
| `YNyny`, `YNyyn`, `Yynyn` (not in pandapower) | pandapower's two-winding transformer in `YNyn` with a magnetising impedance of 1e12 times the short-circuit impedance; and the nodal calculation | equal to 1e-9 |
| `Yyny`, `Yyyn` (not in pandapower): one earthed star that no winding answers | the nodal calculation: open | equal |
| `Dynd`, `Ddyn`, `YNynyn` (not in pandapower) | the nodal calculation alone | equal to 1e-9 |
| An impedance at a neutral | by hand from the network to the tables (`tests/sequence_trafo3w.rs`: `YNyn0d5` with `8 + 2j` ohm at 20 kV, seen from both sides; a 100 ohm reactor as the only way back, `sqrt(3) c Un / 300 ohm` less what the transformer adds); the nodal calculation for eight vector groups with a different impedance at every earthed winding; pandapower's two-winding transformer with `rn_ohm`, `xn_ohm` where the third winding carries nothing (`Dyny`, `Dyyn`, `YNdy`, `YNyd`, `Ydyn`) | equal to 1e-9 |
| An open neutral | pandapower with a star in place of the earthed star (`YNynd` with the second neutral open is `YNyd`, and four more); the nodal calculation | equal to 1e-9 |
| `res_earthing_sc` for a neutral | by hand (`tests/sequence_trafo3w.rs`); the nodal calculation, which gives the current in every neutral for a fault at every terminal | equal to 1e-9 |
| The currents of the three lines at the three sides, with their angles; `res_bus_v_sc` | the tables of the two-winding transformer that is the same circuit (seven pairs of windings, among them `Ydyn` between the second and the third, the three kinds of fault at both buses), which the report above checks by hand and by ampere-turns; Kirchhoff's law per line at the three terminals from the tables alone, six vector groups; by hand: how `3 I0` divides between a delta and the windings, the voltages behind a delta turned by 150 degrees (`tests/sequence_trafo3w.rs`) | equal to 1e-9, angles to 1e-6 degrees |
| `"2ph-g"` | by hand at a three-winding transformer (`tests/sequence_trafo3w.rs`); the formulas of symmetrical components with the impedances of the nodal calculation, all 27 combinations; the same formulas fed with the impedances of the `"1ph"` result on 30 random networks | equal to 1e-9 |
| A star point that nothing reaches | unit tests of the matrix: no row; `tests/sequence_trafo3w.rs`: the currents are those without the transformer | exact |
| A delta at the high-voltage side rated 115 kV at a bus of 110 kV | by hand (unit test and `tests/sequence_trafo3w.rs`); pandapower (`dynyn`) | equal |
| A winding at a bus out of service | pandapower, the ten vector groups, each side; by hand (`tests/sequence_trafo3w.rs`): the current of the fault and what the remaining windings carry; the twelve columns of that side in `res_trafo3w_sc` are NaN and the row of its neutral in `res_earthing_sc` is not in effect (also `python/tests/test_calc_sc_trafo3w.py`, the three kinds of fault) | equal; to 1e-9 |
| Two three-winding transformers, each with an impedance at a neutral, whose labels are not their positions | by hand: the entries of the zero-sequence matrix (unit test of `sequence`), and from the network to the tables with the current of the fault dividing between the two neutrals by their admittances (`tests/sequence_trafo3w.rs`, `python/tests/test_calc_sc_trafo3w.py`, both cases) | equal to 1e-9 |
| The angles of `3 I0` at the sides of the transformer | by hand (`tests/sequence_trafo3w.rs`): what the transformer brings to a fault enters at one side and leaves at the other, where it is counted against its sense | equal to 2e-7 degrees |
| Voltages, and for a three-phase fault the voltages and powers of branches, where a transformer is rated at the nominal voltages of its buses and the ratio is 1 to rounding only (110/30, 110/6, 110/6.3, 20/0.69, 220/30 kV; three windings at 110/20/6, 110/30/10, 220/110/30 kV, and at 110/30/6.3 kV for unbalanced faults) | three-phase: pandapower, every column of `res_line_sc` and `res_trafo_sc` (`python/tests/test_calc_sc.py`; two windings in both cases). Unbalanced: by hand, with the low-voltage side at 10 and at 6 kV (`tests/sequence_trafo3w.rs`), and at five sets of levels, of which 110/20/10 kV is the one whose ratios are 1 (`python/tests/test_calc_sc_trafo3w.py`) | equal to 1e-8 against pandapower, to 1e-9 by hand |
| `zero_path` = 1 through the admittance to earth of an impedance element: a conductance, an inductive and a capacitive susceptance | by hand in ohm (`python/tests/test_calc_sc_trafo3w.py`); unit test of `sequence` | equal to 1e-9 |
| `K_T` of the zero sequence with a characteristic for the short-circuit voltages | pandapower | equal: both take it from the rated values |
| The impedance element, with zero-sequence values that differ by direction and admittances to earth | pandapower on a network built for it, every bus, both cases, with the branch currents; the 161 of the random networks; by hand (`tests/sequence_trafo3w.rs`) | equal; 2.3e-15 on the network built for it |
| A power flow and a three-phase fault with and without all the new data and rows | each other, Rust and Python | identical |
| What is refused | a test for each: unit tests of `sequence` and `earthing`, `python/tests/test_calc_sc_trafo3w.py` | — |

The hand calculations were made by the author of the code, as before.
The nodal calculation is in ohm and knows nothing of per-unit bases or of
the code's two-ports; it shares with the code the reading of the data
(how a pair of windings becomes a star, `K_T`), and that reading is
pandapower's wherever pandapower has the vector group.

### Where it differs from pandapower

| Difference | Why | Size |
|---|---|---|
| The ten combinations pandapower does not have are calculated. pandapower stops ("not supported yet for trafo3w") | they follow from the rule | — |
| An impedance or an open disconnector at the neutral of a winding, through `earthing` | pandapower has no place for it and earths every such neutral solidly | as the data say; in the test with a 100 ohm reactor at a 10 kV neutral 0.063 kA where more than a hundred times that flow into a solid earth |
| A star point that nothing joins to earth has no row. pandapower keeps the leg of an earthed star and joins what floats to the rest through impedances of 1e20 | its matrix is then badly conditioned. Found with `YNyy`, feeders at 20 and 10 kV, nothing else at 110 kV: no zero-sequence current can pass the transformer, and each bus has its own feeder | pandapower 16.62 kA where 13.90 kA flow at 20 kV (+20 %), and 25.25 kA where 15.80 kA flow at 10 kV (+60 %), for the highest currents; for the lowest currents its values are right. That is rounding, measured on one machine. With `Yyy`, where pandapower keeps no leg, it gives 13.90 and 15.80 kA |
| Clock numbers in `vector_group` are read | pandapower compares the string with its list and stops at `"YNyn0d5"` | — |
| `shift_mv_degree`, `shift_lv_degree` that contradict the vector group are refused for an unbalanced fault | as for two windings: the currents of the lines behind the transformer follow them | — |
| Missing zero-sequence data are named by element and column. pandapower stops too, with an error that names neither: an `AttributeError` or a `KeyError` for a column that is not there, a `FloatingPointError` for a value that is not | — | — |
| `res_trafo3w_sc` of an unbalanced fault holds the currents of the three lines per side. pandapower writes one current per side, the positive-sequence current times 3 or sqrt(3) | as for the other branch tables | all |
| Whether a transformer has its nominal ratio, which decides whether voltages are written, is decided to 1e-12. pandapower tests its ratio for equality with 1 (three-phase faults; it has no voltages for unbalanced ones) | where both windings are rated off the voltages of their buses by the same factor it is rounding whether pandapower finds 1 (found after the review, see [M2S, difference 13](M2S.md#where-perunit-differs-from-pandapower-on-purpose)) | of 133 such transformers pandapower leaves the voltages out for 14; where the rated voltages are the nominal ones the two agree |

Looked for and not found: pandapower divides the admittance of a delta
at the high-voltage side (`dynyn`) by the square of the ratio of the
high-voltage branch, whose impedance is already at the star point. That
ratio is 1 by construction (the branch is rated at the high-voltage
winding on both sides, and the star point has the nominal voltage of the
high-voltage bus), so nothing follows from it: with 115 kV rated at a bus
of 110 kV perunit's value, calculated by hand, and pandapower's agree to
3e-15.

Not a difference, but a choice made as pandapower makes it: with a
`trafo_characteristic_table` the positive sequence takes the
short-circuit voltages of the tap position and `K_T` from them, and the
zero sequence takes `K_T` from the rated values.

### Limits

- **No zero-sequence magnetising impedance of a three-winding
  transformer.** pandapower has none, and perunit conforms. A transformer
  without a delta winding on a three-limb core has a finite one: its
  zero-sequence flux closes through the tank. Here `YNyy` is open, where
  such a transformer lets a part of the current of a line-to-earth fault
  through, and `YNyny` passes zero-sequence current from one side to the
  other without anything to earth between. A line-to-earth current at such
  a transformer is too low by what the core would carry. With a delta
  winding the error is small, since the delta is the far lower impedance.
- **A zigzag winding and an auto-connected winding** (`a`) of a
  three-winding transformer are refused by name. An autotransformer with
  a delta tertiary can be given as `YNynd` with the short-circuit
  voltages of its pairs while its neutral is earthed solidly. Its two
  star windings share that neutral, so an impedance there is not `3 ZN`
  in the branch of one winding, and cannot be said.
- **`res_bus_v_sc` is NaN** as soon as the rated voltages of one
  transformer are not to each other as the nominal voltages of its buses,
  as it was for two windings and for three-phase faults. A transformer
  rated at the nominal voltages of its buses has the nominal ratio at
  every voltage level; see the review below for where it had not.
- **A loop around which the phase shifts of the transformers do not add
  up to zero is refused** for an unbalanced fault: the positive sequence
  at one bus then has no one angle against that at another. Transformers
  in parallel whose phase shifts differ are named by a transformer and the
  column of its phase shift, and any transformer of the loop may be the
  one whose data are wrong. A line, an impedance element or a switch that
  closes such a loop (an impedance element between the 20 kV and the
  10 kV side of a transformer in `YNynd`) is named as what closes it, with
  the angle that is left over; it need not be the branch that is wrong
  either. A three-phase fault in the same network is calculated.
- **A zero-sequence star with a leg of exactly no impedance** is refused
  where that leg carries current, by `vk0_hv_percent`, `vk0_mv_percent` or
  `vk0_lv_percent` and the winding: the short-circuit voltages of the
  three pairs can cancel in one leg (8, 12 and 20 percent on equal
  ratings without `K_T`). pandapower stops there too. A leg close to zero
  or below it is calculated as it is given.
- **What circulates in a delta winding** is in no table, and the
  zero-sequence voltage of the star point is not written.
- **The neutral of a two-winding transformer** stays in `trafo.rn_ohm`,
  `xn_ohm`; a neutral disconnector of a two-winding transformer still has
  no place.
- **An impedance element read from a MATPOWER case** has no zero-sequence
  values, so an unbalanced fault in such a network names it.
- **Nothing from a third program**, again. The network of IEC TR 60909-4
  still does not run: it has power station units. pandapower's test
  suite holds, for that network, 0.0634 kA as the line-to-earth current at
  the 10 kV side of a transformer in `Yynd` whose neutral, a remark there
  says, is earthed through 100 ohm; its test of that fault is skipped.
  What is shown here is a transformer of that kind in a network of our
  own, not that network.
  *No longer so since 2026-12-22: the network runs with its power
  station units, and with the 100 ohm given the two 10 kV buses have
  0.0634 and 0.0633 kA. These two are values that pandapower's test
  file quotes without a source and that pandapower does not give;
  perunit's are calculated by hand in a test. They are not shown to be
  a third program's: see the [G report](G.md).*

### Open against the standard

Without the text of the standard, as before; what is recalled is marked.

1. **`K_T` of each pair of windings on the zero-sequence impedances of
   that pair**, with the voltage factor of high voltage for all three
   pairs. As pandapower has it. Recalled: the standard gives three
   factors for a three-winding transformer, one per pair, from the
   reactances of the pairs, and applies correction factors to the
   zero-sequence impedances too; not checked.
2. **No `K_T` on what lies between a neutral and earth.** Recalled: the
   standard says so for transformers; not checked.
3. **`K_T` of the zero sequence from the rated short-circuit voltages
   where a characteristic gives others for the tap position.** As
   pandapower has it; listed because the positive sequence does it the
   other way.

### Review of the addendum

Two reviewers on 2026-12-22, independent of the author and of each other,
with the code and the means to run it against pandapower, and without the
text of the standard. The first was told to find wrong numbers and wrote
a reference of its own: in ohm, with the fault solved in the quantities
of the three lines, derived neither from this code nor from pandapower's.
The second read the code and the documents against each other and
changed the code to see which tests notice. Their scripts are not in the
repository.

Confirmed by the first reviewer:

- **Against its reference**, `"1ph"`, `"2ph"` and `"2ph-g"`, both cases,
  with and without `kt_at_min`, all 27 combinations, clock numbers,
  impedances and open disconnectors at neutrals, rows out of service,
  impedance elements, two transformers in parallel: 3900 tables of
  `res_bus_sc` on 650 random networks of its own (largest relative
  difference 3.1e-10) and 3402 on the transformer between feeders
  (1.1e-11); the six phasors at every end of every line and transformer
  and `res_earthing_sc` in 11 700 faults (7.0e-8 of the fault current);
  251 160 phasors of `res_bus_v_sc` (2.7e-9).
- **Against pandapower** where it has the vector group: 1000 tables on 250
  random networks (7.2e-11).
- **Kirchhoff's laws from the tables alone**: 6.2e-12 of the fault
  current.
- **The difference at a star point that floats** (above): its reference
  gives 13.90 and 15.80 kA, pandapower 16.62 and 25.25 kA. And that the
  delta at the high-voltage side rated off its bus is no defect of
  pandapower (32 cases, the three agree).
- **A power flow and a three-phase fault** are bit for bit the same with
  and without the new columns and rows. The figures of this addendum
  reproduce.

Confirmed by the second reviewer: 58 changes of the code, one at a time,
of which 50 made a Rust test fail (the other eight are below); the hand
calculations of three tests redone in ohm; what pandapower does not have,
against pandapower on equivalent networks; no crash from malformed data
in about 6000 calls.

Found, and fixed:

1. **Voltages were NaN for transformers rated at the nominal voltages of
   their buses, at many voltage levels.** The ratio of a branch is
   `(vn_hv / vn_lv) * (vn_lv_bus / vn_hv_bus)`, and "nominal" was tested
   as `ratio == 1.0`. In floating point `(110 / 6) * (6 / 110)` is one bit
   short of 1, as are 110/30, 220/30 and 20/0.69 kV; 110/20 and 110/10 kV,
   which every test used, give 1. `res_bus_v_sc` of an unbalanced fault
   was NaN in the whole network then, and so were the voltages and powers
   of branches in a **three-phase** fault, where pandapower writes them:
   the same test has been in the three-phase branch results since they
   were written (M2S). Both now use one definition, a ratio within 1e-12
   of 1.
   **This changes three-phase results**: `vm_.._pu`, `va_.._degree`,
   `p_.._mw`, `q_.._mvar` of `res_line_sc` and `res_trafo_sc` hold values
   at those levels where they held NaN. No value that a conformance test
   held changes; the new values are compared with pandapower. A ratio that
   is off by one part in a million still leaves the voltages out, as in
   pandapower. Where both windings are rated off by the same factor
   pandapower's own test, which is for equality too, holds by rounding
   only; that is a difference now, and it is declared (above, and
   difference 13 of the M2S report).
2. **`zero_path` = 1 was described as "the capacitances of lines only"**,
   which the impedance elements of this addendum made false. The mark is
   what it was; the descriptions say what it means (above).
3. **The refusal of a loop of phase shifts named a column that does not
   exist** (`impedance[0].shift_degree`), and could name a transformer
   whose data are right where a line closed the loop. Transformers are
   now taken first, so that a loop of transformers alone names a
   transformer, and a branch without a phase shift that closes a loop is
   named without a column (limits, above).
4. **A zero-sequence star leg of exactly zero was refused as "has no
   series impedance"**, the words of the positive sequence, without a
   column. It names the zero-sequence columns now (limits, above).
5. **Behaviour that no test held**: five changes of the code survived
   the Rust tests, four of them the Python tests too. Rows going to every
   transformer, and the same `side` refused at two transformers (every
   test had one transformer, at position 0); 0 for NaN at the side at a
   bus out of service, and the row of its neutral reported; the
   zero-sequence current of the high-voltage side taken at the wrong end,
   which shows in its angle only. Each has tests now (evidence, above),
   and each of the five changes makes a Rust test fail.
6. In the documents: when the vector-group check of a row of `earthing`
   runs (ADR-0010, amendment 1); that the amendment is proposed, in the
   docstring of `calc_sc`; "measured" beside the figures in the roadmap;
   the status table of `README.zh-CN.md`, which did not know of unbalanced
   faults.

Found, and left:

- The zero-sequence branches of a three-winding transformer carry the
  fields `shift` and `x` of the positive-sequence branch, which nothing
  reads; the branches of two-winding transformers do the same. Two of the
  eight changes that no Rust test noticed are changes of these fields. A
  third changes nothing that can be observed: an earthed star at a bus out
  of service has no branch either way.
- Not checked by either reviewer: anything against the text of the
  standard or a third program; a `trafo_characteristic_table` with
  three-winding transformers in unbalanced faults, which the tests of the
  repository compare with pandapower. Against pandapower only, since the
  reviewer's reference has neither: tap changers of three-winding
  transformers; `ip_ka` and `ith_ka` of unbalanced faults.
- The tests in Python were not run against the five changes of the code
  after they were written; the Rust tests were.

### Tests

`python/tests/test_calc_sc_trafo3w.py` (125); `tests/sequence_trafo3w.rs`
(10); unit tests in `perunit-compile` (`sequence`, `earthing`,
`short_circuit`, and the invariance of the power-flow and three-phase
problems in `lib`) and in `perunit-io`; for the nominal ratio in
three-phase faults `python/tests/test_calc_sc.py`.
`python/tests/random_sequence_networks.py` draws the new elements only
when asked, from a random stream of their own, so the networks of the
report above are what they were.

One test that was there had to change: the unit test of `sequence` that
held the refusal of a three-winding transformer now holds that its
missing `vector_group` is named.

`cargo xtask check` passes, with 176 Rust tests where there were 147;
`cargo xtask python` passes, with 620 tests where there were 475, and 136
skipped as before (`python/tests/study`, which needs two other
repositories). Not run after the review: `cargo xtask reference`, which
passed before it, and the other extras of `cargo xtask check --all` (KLU,
licences, MSRV).
