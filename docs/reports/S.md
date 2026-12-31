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
  positive-sequence currents of the branches on 46 random networks. Since
  2026-12-29 the two read the lowest currents differently
  ([M2S](M2S.md#where-perunit-differs-from-pandapower-on-purpose), differences
  19 and 20), and the networks are written for pandapower so that it follows
  the same reading (`python/tests/reading.py`). As they are drawn 17 of the
  150 differ, all of them in the lowest currents, by up to 15 % in `I"k` and
  17 % in `ip`.
- **Checked without pandapower where it has none**: line-to-line-to-earth
  faults, earthing transformers, the currents of the three lines behind
  transformers, angles, voltages, the capacitive earth-fault current. By
  hand calculation and, for two of them, by an equivalent that pandapower
  can calculate.
- **Compared with PowerFactory 24.0.2** on a 35/10 kV network of 24 buses
  with converters, motors, generators and earthing transformers, for all four
  kinds of fault, highest and lowest currents (added 2026-12-29; until then
  no value came from a third program): 14 904 results in three exports. With a
  grid `I"k` and `3 I0` are equal in every row (7e-7). Off grid they are within
  1.2 %, at the bus of a generator within 4.8 %, and two settings of
  PowerFactory explain all of it. `ip` is within 5 % in 14 348 of the 14 376
  rows that have a current. In the other 28, lowest currents of line-to-earth
  faults at the 35 kV buses of the converter station, it is 10 to 48 % above
  PowerFactory's, which adds up the peaks there in another way. See
  [Against PowerFactory](#against-powerfactory). The standard's own worked
  examples are still missing.
- **Three-winding transformers and impedance elements** in the zero sequence
  (added 2026-12-29): every combination of star, earthed star and delta,
  with what lies between a neutral and earth. Equal to PowerFactory on the
  high-voltage network of IEC TR 60909-4, to pandapower for the groups it
  has, and for all of them to a calculation by the coils on the core.
- **Deliberate differences** from pandapower, measured below.
- **An independent review** found no wrong current, angle or voltage for
  data that are consistent, by hand calculation of 132 cases of its own
  and about 800 random networks. It found that inconsistent data were
  accepted in silence (a phase shift that contradicts the vector group),
  which is fixed, and four more places where perunit and pandapower agree
  and the standard is doubted. See [Review](#review).

## What was built

| Layer | What |
|---|---|
| Model, reader | Zero-sequence columns with pandapower's names: lines `r0_ohm_per_km`, `x0_ohm_per_km`, `c0_nf_per_km`, `g0_us_per_km`; transformers `vector_group`, `vk0_percent`, `vkr0_percent`, `mag0_percent`, `mag0_rx`, `si0_hv_partial`, `rn_ohm`, `xn_ohm`; feeders `x0x_max`, `r0x0_max` and `_min`; since 2026-12-29 transformers of three windings `vk0_hv_percent`, `vkr0_hv_percent` and `_mv_`, `_lv_`, impedance elements `rft0_pu`, `xft0_pu`, `rtf0_pu`, `xtf0_pu`, `gf0_pu`, `bf0_pu`, `gt0_pu`, `bt0_pu`. The table `earthing` of perunit's own (ADR-0010): earthing transformers at buses, what lies between the neutral of a generator and earth, and between a neutral of a three-winding transformer and earth, each with a `closed` column for its disconnector |
| Compile | `perunit_compile::sequence::compile_sequence`: three admittance matrices; for every row whether zero-sequence current returns through an earthed neutral, through capacitances only, or not at all; the angle of the vector groups per row. `perunit_compile::sequence_results`: the result tables |
| Contract | `SequenceFaultProblem`, `FaultKind` (ADR-0005, amendment 4) |
| Solve | `perunit_solve::fault::solve_unbalanced`: the sequence currents of the three kinds of fault, the impedances seen, the columns of the three impedance matrices |
| Python | `perunit.calc_sc(fault=...)`; tables `res_bus_sc`, `res_line_sc`, `res_trafo_sc`, `res_trafo3w_sc`, `res_earthing_sc`, `res_bus_v_sc`; since 2026-12-30 `res_ext_grid_sc`, `res_gen_sc`, `res_motor_sc`, `res_sgen_sc` |

How the zero sequence is modelled:

- **Lines**: series impedance and capacitance. The capacitance is in the
  matrix, so a line-to-earth fault in a network with an isolated neutral
  is the capacitive earth-fault current, with no special case.
- **Two-winding transformers** by vector group: YNd and Dyn as a shunt at
  the earthed side; YNy and Yyn as a shunt through the magnetising
  impedance; YNyn as a T; ZN at the high-voltage side as a shunt. Two
  earthed stars may stand at any even hour: four and eight are none with the
  lines of one side renamed in a circle, which the zero sequence does not
  notice; two, six and ten are those with the coils of one side reversed,
  which turns it by 180 degrees (since 2026-12-30; before, any but none and
  six was refused). A
  neutral impedance counts three times. `K_T` applies as in the positive
  sequence. An earthed star stays when the bus at the other winding is out
  of service, though the transformer is then in no other sequence: its delta
  is closed in itself and its core is where it was (since 2026-12-30,
  difference 12).
- **Three-winding transformers** by vector group: the star of the three
  zero-sequence short-circuit voltages, each on the smaller rated power of
  its pair of windings. An earthed star joins its bus to the star point; a
  delta joins the star point to earth, being closed in itself, also when its
  terminals are open or its bus is out of service; an isolated star is open.
  With one earthed star and nothing to return through it is open altogether
  and no data are asked for. Where two of the windings carry zero-sequence
  current and the third is an isolated star, only the values of these two are:
  there is no test for the others, and no result depends on them (since
  2026-12-30). Two earthed stars whose clock numbers differ by
  2, 6 or 10 hours are wound against each other and turn the zero sequence.
  `K_T` is that of each pair of windings, from its positive-sequence values.
  Three times what `earthing` has between a neutral and earth is in series
  with the winding, without `K_T`; a row that is not in effect isolates the
  neutral; without a row it is earthed directly.
- **Impedance elements**: their own zero-sequence values; without values for
  the direction `to`-`from` those of the other. One that stands for a
  transformer keeps its ratio in the positive and the negative sequence. Its
  angle counts like a vector group; only what is left of it around a loop, a
  phase shifter, stays in the two matrices, turned the other way in the
  negative sequence ([M2S](M2S.md#where-perunit-differs-from-pandapower-on-purpose),
  differences 22 and 26). What its zero-sequence values have to earth is a
  capacitance or, for a resistor, a winding or an earthed neutral, a way to
  earth like that of any other element; what of it stands for a ratio is
  neither.
- **Feeders**: `X0 = x0x X1`, `R0 = r0x0 X0`; an infinite `x0x` is a
  feeder with an isolated neutral.
- **Generators**: isolated unless a row of `earthing` names them; then
  their zero-sequence impedance (with `K_G`, for the highest currents) and
  three times what lies between neutral and earth (without).
- **Results of `earthing`**: `res_earthing_sc` is 0 where the current of the
  fault does not get, which for a line-to-line fault is everywhere, and NaN
  for a row that is not in effect (out of service, its disconnector open, its
  bus without voltage). A row in effect with a value missing is refused where
  that current gets to it, like other data (since 2026-12-30; before, any
  fault with earth was).
- **Results of the sources** (since 2026-12-30): the currents of the three
  lines, `3 I0`, `I1`, `I2`, counted into the network. A feeder and a
  generator earthed by a row of `earthing` have a part of `3 I0`, which is
  the current in the neutral; motors and asynchronous generators none;
  converters feed the positive sequence only.
- **Open**: loads, shunts, motors, static generators, ward equivalents.
- **A part of the network that nothing joins to earth has no rows** in the
  zero-sequence matrix. Its impedance is infinite; nothing is made regular
  with small numbers. Two earthed stars alone join nothing to earth: what
  enters one leaves the other, at the ratio of their turns. Two such
  transformers in parallel do if their ratios differ: what enters both does
  not leave both, and the rest goes through the neutrals. Two of 110/35 kV and
  40 MVA, one of them at 115.5/35 kV, make 26 A of it for a line-to-earth
  fault at 35 kV (until 2026-12-30 none, for three windings).
- **A current can circulate where none returns.** An impedance element whose
  zero-sequence values in its two directions differ can make something else of a
  voltage and nothing of a current. Beside a line it returns nothing, and `3 I0`
  goes around the two all the same, driven by the displaced neutral. That part
  of the network is in the matrix, which is singular then. At 20 kV without an
  earthed neutral an element of 1.2 + j4 ohm that makes 5 % more of the voltage
  at one end than at the other, and 3 + j9 ohm of line beside it, have 0.139 kA
  going around for a line-to-earth fault at the lower end, and the neutral
  displaced by 1.138 p.u. at the other instead of 1.10. With a ratio for which no
  displacement reaches a bus nothing limits what a fault to earth there brings
  about, and it is refused.
- **Vector groups are not in the matrices.** The angle by which each row's
  positive sequence is turned is kept beside them and applied when the
  currents and voltages of the three lines are written; the negative
  sequence is turned the other way.
- **The fault impedance** is in every faulted line, so in each sequence
  network, as pandapower has it.
- **The negative sequence has the impedances of the positive one**: the
  model has no negative-sequence reactance of machines. Of an element whose
  two directions differ the two change places, as they do in every network of
  impedances and transformers.

## Where perunit differs from pandapower, on purpose

Measured on the random networks with the difference switched on
(`random_net(seed, what)`), 150 networks each in a run for this report;
the test suite pins 30 of them.

| # | Difference | Why | Networks that differ | Largest relative difference |
|---|---|---|---|---|
| 1 | Missing zero-sequence data are an error that names element and column. pandapower takes the positive-sequence `vk` where `vk0_percent` is zero throughout, and gives every generator the admittance `1 / (1e3 + 1e3j)` | a default nobody chose is a result nobody can vouch for | — | — |
| 2 | The neutral impedance of a YNyn transformer is at the high-voltage neutral. pandapower adds it to the short-circuit impedance and splits the sum by `si0_hv_partial` | one column cannot describe two neutrals; decided by the project lead, 2026-12-18 | 5 | 0.40 (`Z0` as a complex number; `rk0_ohm` alone 0.73) |
| 3 | An earthed zigzag at a high-voltage side is referred with the ratio of that side; pandapower uses the other side's | it is connected there | 27 with the side rated 5 % off nominal | 0.09 (`Z0` as a complex number; `rk0_ohm` alone 0.17) |
| 4 | A feeder with an isolated neutral (`x0x = inf`) is calculated | pandapower fails with NaN in its matrix | all with `"1ph"` | — |
| 5 | The branch tables hold the currents of the three lines, `3 I0`, `I1`, `I2`. pandapower writes one current per end: the positive-sequence current times 3 (`"1ph"`) or sqrt(3) (`"2ph"`) | that is the current of no line once the zero sequence spreads differently from the positive one or a delta winding lies between: for a line-to-earth fault behind Dyn it gives sqrt(3) times the current of the two lines that carry any | all | — |
| 6 | A `shift_degree` that contradicts `vector_group` is refused for an unbalanced fault: the clock number if the group has one, odd multiples of 30 degrees between a star and a delta or a zigzag and even ones between any other pair (zigzags and the two shifts of a three-winding transformer added 2026-12-29). So is a loop of transformers whose shifts do not add up. Both only where the fault is: in a part of the network that nothing joins to it no current depends on them (since 2026-12-30; before, one such transformer anywhere stopped every unbalanced fault). pandapower reads neither column for this | the currents of the lines behind the transformer follow it, and pandapower's default of 0 with a group such as Dyn5 gives currents of `2/3 : 1/3 : 1/3` where `1/sqrt(3) : 1/sqrt(3) : 0` flow (found by the review) | — | — |
| 7 | `ip_ka`, `ith_ka` of a line-to-earth fault are written; pandapower leaves them NaN at the bus | see [Open against the standard](#open-against-the-standard) | all with `"1ph"` | — |
| 8 | A winding of a three-winding transformer that the zero sequence cannot pass is no branch (added 2026-12-29). pandapower gives it an impedance of 1e20 p.u. | where the part of the network behind it has no capacitance to earth its voltages are left to rounding, which then reaches the rest. Taking the capacitances away there, which cannot change a current at 110 kV by more than 1e-4 of it (seen by making them ten thousand times smaller), changed what pandapower gives at 110 kV by 1 to 160 % | 27 of 150 random ones with `"1ph"`; in 18 more its matrix is singular | 1.6 (`ikss_ka`) |
| 9 | Every vector group of three windings of Y, YN and D is calculated (added 2026-12-29); pandapower has 17 of the 27 and raises for the others, `YNynyn`, `Ddyn` and `Dynd` among them. It does not read which way two earthed stars are wound | a group is made of its windings; the turn matters where a second path joins the two sides, and for the angle of the currents behind | — | — |
| 10 | Converters feed the positive sequence of an unbalanced fault and are open in the two others (added 2026-12-29; before, they were left out with a warning). They raise the voltage that drives the fault, `c Un / sqrt(3)`, by `sum |Z1_kj| I_j`, and every current grows in proportion. pandapower adds `sum |Z1_kj| I_j / |Z1_kk|`, what they add to a three-phase fault, to every kind of fault | superposition; with it a line-to-line fault is `sqrt(3)/2` of the three-phase one with converters as without, with pandapower's sum it is not | all with converters | a 10 kV feeder of 100 MVA with converters of 20 MVA behind 1 km of cable: 0.030 to 0.033 (`"2ph"`); `"1ph"`: at most 0.03 where the zero-sequence impedance of the feeder is its positive-sequence one, 0.13 to 0.15 where it is three times that |
| 11 | `g0_us_per_km` of a line counts, beside `c0_nf_per_km`. pandapower's short-circuit calculation leaves it out | it is the loss a cable has in the zero sequence, and is seen where capacitances are the only way back (the row was missing here until 2026-12-29; the difference is as old as the zero sequence of lines) | none: the random networks have no such value | 20 km of cable with 240 nF/km and 30 µS/km at 20 kV, isolated neutral: 0.0622 against 0.0579 kA, 0.07 |
| 12 | A two-winding transformer with an earthed star at a bus in service joins it to earth also when its other bus is out of service (added 2026-12-30). pandapower takes such a transformer out of all three sequences; the same one with that end opened by a switch it keeps | a delta is closed in itself and a core is a core, whatever is done at the other terminals. For three windings both programs have it so | none: the random networks have no such bus | 20/0.4 kV, 0.63 MVA, YNd, behind 1 km of line and 200 MVA: `"1ph"` at its high-voltage bus 3.279 against 2.944 kA, 0.10; pandapower gives 3.279 with the end opened by a switch |

The differences of the positive sequence are those of
[M2S](M2S.md#where-perunit-differs-from-pandapower-on-purpose). Its number 37, on
impedances as good as zero, holds for each of the three sequences.

Not a difference in a result, but in what is offered: `fault="2ph-g"`,
`res_earthing_sc`, `res_bus_v_sc`, the `earthing` table and the currents of
the sources are not in pandapower.

## What it does not do

- **The negative- and zero-sequence current of converters.** They are open
  there. See the next section.
- **Zero-sequence data that are missing** are asked for where a fault with
  earth reaches the element. A line-to-line fault needs none, nor does a
  fault with earth that a delta winding or a missing connection keeps apart
  from it.
- **The core of a three-winding transformer without a delta.** Its
  zero-sequence flux returns through air, tank and yokes, and with three
  limbs that is a way back for zero-sequence current that no column
  describes. Where the network is earthed otherwise as well the currents to
  earth are too low by it. Where they return through capacitances only, the
  core is a coil beside these, and the current is too high, or too low if the
  coil has less than half of their reactance: 20 km of 110 kV cable with
  200 nF/km give 267 A, with a core of 10 p.u. of 40 MVA 196 A, with one of
  0.6 p.u. 858 A. Both calculations warn. A
  stabilising winding that is not brought out is a delta and belongs into
  `vector_group`.
- **Autotransformers** (`YNa0`): not a vector group here. One with a delta
  and a neutral earthed directly can be given as `YNynd` with the
  short-circuit voltages of its test report: seen from its terminals the star
  is the same. The current in its one neutral is then the phasor sum of
  `3 I0` at the two sides, in kA of each side. An impedance at that neutral
  cannot be given: it would be common to both windings.
- **An impedance between the joint of a line-to-line-to-earth fault and
  earth.** The fault impedance is in each faulted line; for a
  line-to-line fault the lines are joined through twice the value.
- **An earthed zigzag at a low-voltage side, or in a three-winding
  transformer**: refused where a fault with earth reaches it.
- **The mutual coupling of the zero sequences of parallel lines.** On a
  double-circuit line the zero-sequence impedance of each circuit and the
  split of `3 I0` between them are wrong by what the coupling is; a
  directional or distance earth-fault setting must not be taken from here
  for such lines.
- **Voltages where the network has no state without current.** Before the
  fault no load flows, the faulted bus has the voltage factor `c`, and the
  ratios of the transformers on the way give the voltage of the others
  (since 2026-12-29; before, one transformer off its nominal ratio, such
  as 35/10.5 kV on a 10 kV bus, left the whole table NaN). Unlike
  transformers in parallel drive a current without any fault: the
  positive-sequence and line voltages are NaN then. The zero- and
  negative-sequence voltages are the fault's alone and are written all the
  same. Where the neutral of the network the fault is in floats without any
  capacitance, the fault holds it, since it puts a line at the voltage of the
  earth: the two others have `√3 c` in a line-to-earth fault (since
  2026-12-30; before, the zero-sequence and line voltages were NaN there).
  Converters raise that as they raise a current (difference 10), by up to
  their share in a three-phase fault, and a warning says so: calculate such
  voltages with the converters out of service. Behind a delta winding, or in
  a network of its own, no neutral is displaced.
- **Arc suppression coils by tuning.** A coil can be given as `xn_ohm` of
  an earthing; the residual current then depends on a difference of two
  large numbers and on losses and harmonics that the data do not hold. One
  without resistance that is tuned exactly leaves no current at the fault and
  carries the voltage of the neutral (until 2026-12-30 about every second
  such network was refused, by what rounding made of its matrix). Where the
  impedances a fault sees cancel and nothing limits its current, the error
  names the bus.
- **Faults elsewhere than at a bus, simultaneous faults, open conductors.**
- **The decay of generators**: the breaking current of an unbalanced fault is
  its initial one, by the standard ([M2S](M2S.md#breaking-current)).

## Limits of the method, whatever the implementation

- **Converters.** For an unbalanced fault a converter is a source of
  positive-sequence current here. What a real one feeds into the negative
  sequence is control and grid code, and it decides whether
  negative-sequence and directional elements work; a grid code that asks
  for negative-sequence support (VDE-AR-N 4110, 4120) is not in the
  method. In a network fed mainly by converters the negative-sequence
  currents here are those of the feeders and machines alone.
- **Converters in faults that leave the voltage up.** The method counts a
  converter with `k` times its rated current whatever the voltage does.
  Where the neutral is earthed through a resistor or a coil, or not at all,
  a line-to-earth fault leaves the positive-sequence voltage where it was;
  a real converter then feeds its load current and not `k In`. In the
  study's off-grid mode T4-M21 the converters raise the earth-fault current
  at 35 kV from 0.40 to 1.22 kA, for which the voltage of the neutral would
  have to be 63 kV; PowerFactory has 1.20 kA there, by the same method.
  `calc_sc` warns where this happens and the converters add more than 5 %.
  It can happen without any impedance to earth: where converters are strong
  against the network, a line-to-line fault with their full current leaves
  the positive-sequence voltage above what it was.
  For an earthing resistor or an earth-fault setting take the currents
  without converters, or the manufacturer's `k` for this kind of fault: the
  2016 edition is said to ask for one per kind of fault.
- **The voltages are those of the method.** Before the fault the faulted
  bus has its voltage factor and no load flows. An
  earth-fault factor or a temporary overvoltage read from `res_bus_v_sc`
  carries the factor `c`.
- **The currents in branches are those the fault draws**, with `k In` of the
  converters in the same part of the network on their way to it and to the
  feeders. Load and the charging current before the fault are not in them.
- **Small earth-fault currents** (isolated and resonant-earthed networks)
  are the difference between what the method neglects and what it keeps:
  the capacitance of everything that has none in the data (busbars,
  machines, surge capacitors, cables given as impedances without `bf0_pu`,
  `bt0_pu`) is missing from the current.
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
| `ikss_ka`, `rk_ohm`, `xk_ohm`, `rk0_ohm`, `xk0_ohm`, `skss_mw`, `ip_ka`, `ith_ka` at every bus, `"1ph"` and `"2ph"` | pandapower | 150 random, written for the same reading of the lowest currents (see the summary); 56 combinations on a network built for it | equal; largest relative difference 6.1e-12 |
| Positive-sequence current at both ends of every line and transformer | pandapower's branch currents, which are that current times 3 or sqrt(3) | 46 of 60 random (pandapower fails on 14) | equal to 1e-8 |
| The zero-sequence admittances as formulas | pandapower's `rk0_ohm`, `xk0_ohm` (`validation/zero_sequence_model.py`) | seven vector groups, both cases, with and without neutral resistor | 1e-14, the two differences above apart |
| Currents of the three lines and `3 I0` in branches; the turn of vector groups | hand calculation | Dyn: line-to-earth (two lines at `1/sqrt(3)`), line-to-line (`1 : 1 : 2`), line-to-line-to-earth; Dyn1, Dyn5, Dyn11: which two lines and in which sense, by ampere-turns per limb | equal to 1e-9 |
| `"2ph-g"`: currents of the three lines, current into earth | the formulas of symmetrical components in the test, fed with the impedances of the `"1ph"` result and the source voltage of the `"2ph"` result; `I"kE2E = sqrt(3) c Un / abs(Z1 + 2 Z0)` | 60 random, every bus | equal to 1e-9 |
| A row of `earthing` at a bus | pandapower with a YNd transformer to an empty bus in its place | 40 random, both cases | equal to 1e-8 |
| Three-winding transformers, `ikss_ka` of `"1ph"` | PowerFactory's values in pandapower's test suite: the high-voltage network of IEC TR 60909-4 without its power station units | four networks (`YNyd`; `Yynd` with `YNyd`; two `YNynd`, highest and lowest currents), four buses each | within 1.1e-4 kA, half of which is their rounding; the lowest with `kt_at_min=True` |
| Power station units (2026-12-30), `ikss_ka` of `"1ph"`: a unit alone, with a feeder, in the high-voltage network of IEC TR 60909-4 as a unit, as generator and transformer, and without the generator | values in pandapower's test suite, PowerFactory's and those of an example in IEC TR 60909-4:2021 (4.4.2) | five networks, 14 buses | within 7e-5 kA, 1e-5 where more decimals are given |
| Three-winding transformers with reactors: every column of `res_bus_sc` pandapower has | pandapower, 13 vector groups | 60 random in the test suite, 300 in a run for this report | equal to 1e-8 (2e-11 in the run) |
| Currents of the three lines at the three ends, `res_earthing_sc`; neutrals earthed directly, through an impedance, not at all | the coils on the core: ampere-turns per limb and Kirchhoff's current law at the terminals (`python/tests/windings.py`), with Kirchhoff's law at every bus | all 27 combinations of windings and random clock numbers, 5 791 faults of the three kinds in a run for this report | 8e-9, the accuracy of that calculation |
| the same with tap changers and converters, by `calc_fault` | the same, and the branch law of every other element | 24 random in the test suite | 1e-6 |
| The division of an earth-fault current between a neutral resistor and the capacitance of a cable; `res_earthing_sc` | hand calculation | a 35 kV station, 6 ohm earthing transformer with 50.5 ohm | equal to 1e-9 |
| Capacitive earth-fault current of an isolated network | `sqrt(3) c Un omega C0` | two built for it | within 1 % (the estimate neglects the series impedances) |
| Voltages: sound lines `a^2 E - I0 (Z0 - Z1)`, `U = R I` across a fault resistance, neutral of an isolated network at `c`, sound lines at `sqrt(3) c` | hand calculation | three built for it | 1e-9; the isolated network within 1 % |
| Angles: current against source voltage; `3 I0` against `-U0` at the head of a line by the angle of the zero-sequence impedance behind | hand calculation | one built for it | 1e-9, 1e-6 degrees |
| Limits of the solver: equal sequence impedances give the three-phase current; no way back gives no current to earth | by construction | unit tests | exact |
| A power flow and a three-phase fault with and without all the new data | each other | Rust and Python | identical |

Tests: `python/tests/test_calc_sc_unbalanced.py`,
`python/tests/test_three_windings.py`,
`python/tests/test_against_powerfactory.py`, `python/tests/test_sc_standard.py`,
`tests/sequence_results.rs`, `tests/sequence_faults.rs`, unit tests in
`perunit-compile` (`sequence`, `earthing`, `caveat`) and `perunit-solve`
(`fault`).

### Against PowerFactory

Added 2026-12-29. The TR4 study built its topology T4 in PowerFactory 24.0.2
and exported three runs by IEC 60909-0:2016: faults at every bus in five
operating modes with every outage, 4 968 results each. `python/tests/powerfactory_t4.py`
builds the network from the same tables the PowerFactory model was built
from, and puts it into the same states: the breaker positions of all 98
recorded states are the same.

| Rows of one export | Compared | Largest relative difference |
|---|---|---|
| Four modes with a grid, 3 368: all four faults, highest and lowest | `I"k` and `3 I0` as calculated | 7e-7 |
| the same | `ip` as calculated | 7e-7, but for the lowest currents of 10 or 12 faults to earth at a 35 kV bus (below) |
| Off grid, one or two generators, 200: three-phase, lowest | `I"k`, `ip` as calculated | 1e-7; at the bus of a generator whose main transformer is in PowerFactory has 1.05 times the current (18 rows) |
| Off grid, 1 600: all four faults, highest and lowest | `I"k`, `3 I0` as calculated | 0.012, and 0.048 at the bus of a generator |
| the same | `ip` as calculated | 0.048, but for the lowest current of 4 line-to-earth faults at a 35 kV bus (below) |
| the same | `I"k`, `3 I0` with two settings of PowerFactory taken over | 4e-6 |

Of the 4 968 rows 176 have no current, in PowerFactory and here.

- **The two settings.** PowerFactory looks for power station units by itself
  (`i_autopsu = 1`) and takes the generator and the 35/10 kV main transformer
  of the station for one. It is none: load, motor and generator are at the
  same 10 kV bus. For the lowest currents that errs on the unsafe side, 10.30
  instead of 9.81 kA. And the type of the generator has no negative-sequence
  resistance (`r2sy = 0`), which the study did not mean. Since 2026-12-30
  perunit has power station units too, for generators that name their
  transformer ([M2S](M2S.md#power-station-units)). With these named `I"k` of
  the three-phase faults is PowerFactory's as it is within 1e-7, for the lowest
  currents everywhere and for the highest at the generators. The highest
  elsewhere are up to 0.4 % above, since PowerFactory relates the reactance of
  the transformer in `K_S` to the rating of the generator; with that taken over
  they are within 1e-7 too. `ip` differs by 0.02 % where nothing but a generator
  and motors feed a fault, for which PowerFactory adds their peaks.
- **The peak currents that differ** are at a 35 kV bus of the converter
  station whose sister bus is lost, lowest currents, faults to earth.
  PowerFactory adds the peaks of the branches there, those of the lines'
  charging currents without a factor. For a line-to-earth fault it then has up
  to 21 % less than with the factor of the three-phase fault (0.058 against
  0.073 kA, with a grid), and off grid 32 % less (0.64 against 0.94 kA); for a
  line-to-line-to-earth fault 0.02 % more. For one of these faults it takes
  the factor of the three-phase fault itself in the run with the 10 kV tie
  closed, and the two are equal there.
- **What this did for perunit**: before 2026-12-29 the highest currents of
  unbalanced faults were 11 to 22 % too low in the modes with a grid and up
  to 67 % off grid, because converters were left out, and the lowest
  three-phase currents off grid 5.8 % too high, because of `K_G`. The test
  fails on that state.
- **What it does not check**: zero-sequence impedances of transformers,
  feeders and generators (every neutral but those of the earthing
  transformers is isolated in this network), `K_T` other than 1, three-winding
  transformers, low voltage, fault impedances, currents in branches.

What the evidence does not cover:

- **The standard's own examples.** Of the network of IEC TR 60909-4 the
  high-voltage part is compared above for faults with earth, since 2026-12-30
  with one of its power station units as well. The whole, with two units and the
  busbars at medium voltage, is compared for three-phase and line-to-line faults
  only ([M2S](M2S.md#power-station-units)): there are no values for a fault with
  earth in it that could be used.
- **Three-winding transformers against a measurement or a second program
  with neutral impedances or tap changers**: the coils on the core are a
  calculation by the author of the code.
- **Generators and a row of `earthing` at one against another program**: the
  test suite has one generator with its neutral earthed by hand calculation,
  highest and lowest currents, and random networks in which `calc_sc` and
  `calc_fault` agree. PowerFactory's network has one or two generators, all
  with an isolated neutral.
- **The split of `3 I0` over parallel paths**: in the test suite only by the
  laws every element obeys, in random networks with `calc_fault` and where
  there are three-winding transformers with `calc_sc`. The reviewer calculated
  it by hand (below); those scripts are not in the repository.
- **Zigzag windings** beyond the comparison with pandapower.
- **The hand calculations in the repository were made by the author of
  the code**; those of the review by the reviewer, independent of both.

## Open against the standard

Neither the author nor the reviewer had the text of the standard. The audit
of 2026-12-29 looked for quotations by others; what it found is added to each
point. A quotation by others is not the text: someone with the standard open
should still check them.

1. **`ip` and `Ith` of unbalanced faults with the factors `kappa` and `m`
   of the three-phase fault.** pandapower does it for `"2ph"` and writes
   nothing for `"1ph"`. *2026-12-29: confirmed by quotation* (2001 edition,
   4.3.2 to 4.3.4, and a manufacturer's guide): the factor of the
   three-phase fault at the same place may be used, and `Ith` takes the
   current of the unbalanced fault.
2. **The voltage factor of a line-to-earth fault.** `c` is that of the
   faulted bus, as for three-phase faults. For low-voltage networks the
   lowest line-to-earth current is the one that decides whether a
   protective device disconnects; whether the standard's `c_min` and
   conductor temperature are all it asks for there was not checked. *Open.*
3. **`K_T` on the zero-sequence impedance of a transformer and not on
   its neutral impedance**; `K_G` likewise for generators. *2026-12-29:
   confirmed by quotation* (2016, 6.3.3 and 7.1.2: the factors apply to the
   negative- and zero-sequence impedances too, "with exception of the
   impedances between neutral point and earth").
4. **The neutral impedance of a transformer with `parallel` above 1** is
   one impedance for all units, where every other value of the row is
   per unit. If each unit has its own resistor the earth-fault current
   here is about half of what flows. As in pandapower; found by the
   review. *Since 2026-12-29 `calc_sc` warns where it matters.* Give such
   transformers as rows of their own.
5. **`m = 0` for the thermal equivalent current where `kappa` exceeds
   1.99** was taken from pandapower. *Corrected on 2026-12-29*
   ([M2S](M2S.md#where-perunit-differs-from-pandapower-on-purpose),
   difference 15): the formula tends to 2 there.
6. **The capacitive earth-fault current is not a result of IEC 60909-0.**
   *2026-12-29: confirmed by quotation of the official preview* (clause 1:
   a single line-to-earth fault in an isolated or resonant-earthed network
   "is beyond the scope of ... this standard"). The current here has the
   voltage factor in it: 10 % above `sqrt(3) omega C0 Un` for the highest
   currents.
7. **The lowest currents scale the whole `r0_ohm_per_km`** by the
   conductor temperature, as pandapower does. The part of it that is the
   return through earth does not heat. *Open:* no rule was found. A current
   that is too low is the cautious side for protection that has to pick up.
8. **The open places of [M2S](M2S.md#open-against-the-standard)** carry
   over, since the positive sequence is that network.

What an upstream network contributes capacitively is not in the data of a
feeder: `x0x_max` and `r0x0_max` describe an inductive source. For one with
an isolated neutral (`x0x_max = inf`) and a known earth-fault current `Ic`,
add a line of 1 km with negligible impedance from the feeder's bus to an
empty one, with `c0_nf_per_km = Ic / (sqrt(3) * omega * Un)`: 60 A at 35 kV
are 3150 nF. The current is then `c Ic`
(`test_an_isolated_network_upstream_as_a_line_to_an_empty_bus`).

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

- **A third program.** Done on 2026-12-29 for two of the three cases named
  here: the 35 kV line-to-earth fault of TR4 off grid behind the 50.5 ohm
  earthing, and line-to-line-to-earth faults
  ([Against PowerFactory](#against-powerfactory)). Still wanted: the `3 I0`
  of every branch in a meshed network, and transformers and feeders with an
  earthed neutral. A new run of T4 with `i_autopsu = 0` and
  `r2sy = 0.0075` should give the off-grid values without anything taken
  over: for the fault at `BUS_LOAD_10_II` after `OUT_LINE_STATION_I` with
  `GEN_B`, `I"k` 28.7999 kA and `ip` 56.4389 kA highest, `I"k` 9.8104 kA
  lowest.
- **The text of the standard** for the points above. GB/T 15544.1-2023 is a
  modified and not an identical adoption of IEC 60909-0:2016 (catalogue entry;
  see [M2S](M2S.md#open-against-the-standard), editions).
- **What comes next in this line**, if anything: the coupling of parallel
  lines. Three-winding transformers in the zero sequence, what converters feed
  into the negative sequence and faults fed by converters alone ([K4](K4.md))
  came on 2026-12-29, power station units
  ([M2S](M2S.md#power-station-units)) on 2026-12-30.
