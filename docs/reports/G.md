# G report: power station units and the network of IEC TR 60909-4

- Date: 2026-12-22; reviewed 2026-12-22 and 23; corrected and verified
  2026-12-23. What the verification found, and what is left of it, is
  under [Verification](#verification)
- Branch: `claude/optimistic-brown-b78vx9`
- Decision behind it: [ADR-0011](../adr/0011-a-network-per-fault-location.md),
  which is **proposed and not accepted**: a network with power station
  units is compiled once per kind of fault location
- Standard: IEC 60909-0:2016. **The text was not at hand.** Every formula
  below is written from memory and marked "recalled"; none carries a
  clause number. Each was validated numerically against pandapower and by
  hand
- Compared against: `pandapower.shortcircuit.calc_sc`, pandapower 3.5.6;
  hand calculation; the values that pandapower's test file
  `test_iec60909_4.py` quotes, most of which are pandapower's own output
  ([below](#where-the-quoted-values-come-from))
- Reviewed by two reviewers, independent of the author and of each other,
  and the corrections verified by a third party independent of all of
  them; what they found is fixed or listed under [Review](#review)

## Summary

- `perunit.calc_sc` calculates networks with **power station units**: a
  synchronous generator with its unit transformer, with or without an
  on-load tap changer. Until now such a network was refused.
- A unit is corrected by where the fault is. For a fault outside the
  unit, generator and transformer have `K_S` (`K_SO` without a tap
  changer); for a fault at the bus of its generator the generator has
  `K_G,S` (`K_G,SO`), the transformer no factor, and the voltage source
  is that of the generator's rated voltage. So the network is compiled
  **once for all buses outside the generators of units and once more for
  every such generator's bus among the faulted buses**; every row of
  `res_bus_sc` comes from the network of its own fault. The numeric
  contract and the solve layer are unchanged.
- **Equal to pandapower** where both calculate the same: three-phase and
  line-to-line faults at every bus, line-to-earth faults at every bus but
  those of the units' generators; on a network built for it, in eight
  arrangements of the data, and on 60 + 40 + 60 random networks with
  units. Differences below 1e-9 relative, below 1e-8 on the random
  networks with zero-sequence data. The unit transformers of all these
  networks are YNd or Yd. The other vector groups are compared on one
  network: YNy, Dd, Yy, Dy and ZNd agree; Dyn, Yyn, YNyn and ZNyn agree
  where the rated voltages of the transformer are the nominal ones of
  its buses and nothing is at its neutral, and are difference 9
  otherwise.
- **The complete test network of IEC TR 60909-4 runs**, with its two
  units, its three-winding transformers and its motors. Of 138 values
  that pandapower's test file quotes for it and for its smaller
  variants (currents and powers of three-phase, line-to-line and
  line-to-earth faults), 130 are reproduced within 1e-4 kA or 1e-2 MW.
  The eight others are named below: four peak currents of one small
  network (within 0.022 kA, 0.05 %; pandapower gives perunit's values
  there), and the line-to-earth current at the buses of the two
  generators, where 0.0001 kA is quoted and perunit has zero.
- **What that agreement is worth.** The file names no source for the 88
  values of the complete network, and the 68 of them for three-phase and
  line-to-line faults are pandapower's own output, rounded or cut off to
  the digits quoted (66 and 2): reproducing them says no more than the
  comparison with pandapower does. 50 values
  of the smaller networks are in lists named `ikss_pf`, `ip_pf`; that
  name is all that says they are another program's. **No value here is
  shown to come from a third program, and none is a figure of the
  technical report**, which was not at hand: nothing here says that
  perunit reproduces the report.
- **The line-to-earth current at the 10 kV buses is 0.0634 and
  0.0633 kA**, as quoted, once the reactor of 100 ohm at the neutral of
  the three-winding transformer T6 is given, as a row of `net.earthing`.
  Without the reactor, which pandapower cannot express, both programs
  give 25.5 and 19.0 kA there. These two quoted values are not
  pandapower's; perunit's are calculated by hand in a test.
- **Ten deliberate differences** from pandapower, each measured and
  pinned by a test. The largest: a reactor at the neutral of the
  low-voltage star of a unit transformer, which pandapower counts with a
  thirtieth of its impedance between 110 and 20 kV (7.8 kA where 3.6 kA
  flow); `p_T` taken from the range of a tap changer (2.2 %); a
  generator that is no unit at the bus of a unit's generator (0.4 %, and
  4.9 % where its rated voltage is another).
- **Six places where perunit does what pandapower does and the standard
  is doubted**, with sizes: the largest is the factor `K_T,S` of the unit
  transformer, which neither applies (it would take 4 % from the current
  at the generator's bus in the example).
- **Absurd values of a unit are refused by name only where they leave
  the transformer no impedance at all** (`xdss_pu` from about 3e153 in
  the example). Short of that they are calculated, and from about ten
  orders of magnitude of absurdity the numbers are not those of the
  formulas: with `xdss_pu = 1e10` a result is off by up to 2e-5, from
  1e16 no digit is right, a peak current can come out infinite, and the
  solver may refuse the matrix without naming anything. This is double
  precision on admittances that far apart, the same for an ordinary
  line of 1e-10 ohm per km and in pandapower. It was found in the
  measurement that closed this work and is **not fixed**:
  [Absurd values of a unit](#absurd-values-of-a-unit), and "For the
  project lead".

## What was built

| Layer | What | Where |
|---|---|---|
| Model | `trafo.oltc` (whether the unit transformer has an on-load tap changer) and `trafo.pt_percent` (an off-load tap that is permanently used), with pandapower's names; `gen.power_station_trafo`, `trafo.power_station_unit` and `gen.pg_percent` were there | `perunit-model` |
| Compile | `Variant` (`Outside`, `AtGenerator(bus)`) in `ShortCircuitOptions`; the units of a network with their factors (`UnitRatings::outside`, `::at_generator`); `ShortCircuit::variants_of` says which networks the faults at given buses need, `rows_of` gives a compiled network the rows it serves and no others; a network writes no row of a fault that is not its own, in the bus table and in the branch tables. `ResultTable::fill_from` puts the tables of the networks together | `perunit-compile/src/short_circuit.rs`, `results.rs` |
| Compile, zero sequence | the leakage impedance of a unit transformer has the factor of the unit where a network transformer has `K_T`; what lies between a neutral and earth has none; the zero-sequence impedance of a generator has the factor the generator has in the network of the fault | `perunit-compile/src/sequence.rs`, `sequence_results.rs` |
| Numeric contract | unchanged | |
| Solve | unchanged | |
| Python | `perunit.calc_sc` compiles and solves each network that is needed and merges the rows; the branch tables of a fault are those of its network | `python/src/lib.rs` |

The loop over the networks is in whoever calls both layers: the Python
binding and the Rust integration tests. The compile layer does not depend
on the solve layer and cannot hold it; the facade crate re-exports and
holds no code. See the ADR for the alternatives.

What the elements of a unit do for a fault (all formulas recalled):

| Fault | Generator of the unit | Its transformer | Voltage source |
|---|---|---|---|
| anywhere but at the bus of the unit's generator | `K_S (R_G + jX"d)`, with a tap changer `K_S = (U_nQ / U_rG)² (U_rTLV / U_rTHV)² c_max / (1 + \|x"d - x_T\| sin φ_rG)`; without one `K_SO = U_nQ / (U_rG (1 + p_G)) · U_rTLV / U_rTHV · (1 - p_T) · c_max / (1 + x"d sin φ_rG)` | the same factor on its short-circuit impedance, in the zero sequence too | `c Un / sqrt(3)` of the faulted bus |
| at the bus of the unit's generator | `K_G,S = c_max / (1 + x"d sin φ_rG)`; without a tap changer `K_G,SO = K_G,S / (1 + p_G)` | no factor | `c U_rG / sqrt(3)`, with `c` of the bus |

`U_nQ` is the nominal voltage of the bus at the transformer's
high-voltage side; `x_T` the reactance of the transformer per unit;
`c_max` that of the generator's bus; `p_G` is `gen.pg_percent`, `p_T` is
`trafo.pt_percent`. For the peak current by method C the generator's
fictitious resistance has the factor of the network it is in. For the
lowest currents the factors keep `c_max`, as `K_G` does. A transformer
marked `power_station_unit` that no generator in service names has no
factor at all, as in pandapower.

What else is at the bus of a unit's generator, for a fault at that bus:
a generator that names no transformer has its `K_G` with the rated
voltage of the unit's generator where the nominal voltage of the bus
stands otherwise (difference 8); a feeder, a motor or an asynchronous
generator has the impedance it has anywhere (row 6 of "Open against the
standard").

Refused by name, with element and column: a generator that names a
transformer which does not exist, which is not marked
`power_station_unit`, which another generator in service names already,
or whose low-voltage side is not at the generator's bus (buses joined by
closed switches are one bus); generators of units at one bus whose rated
voltages differ, since the voltage of a fault there has to be one;
`pt_percent` not between -100 and 100 (the two are refused too);
missing rated values; rated values
with which the factor of the unit is no number above zero, or with which
the transformer has no usable impedance: the impedance with the factor,
its reciprocal, or one of the two at the equivalent frequency of method
C is not finite or is zero (`xdss_pu` from about 3e153 in the example). What
values short of that do is under
[Absurd values of a unit](#absurd-values-of-a-unit).

Reproduce everything below:

```bash
cargo xtask check
```

```bash
cargo xtask python
```

## Evidence, case by case

### By hand

`tests/power_station_units.rs`: a feeder (4000 MVA), 12 km of 110 kV
line, a unit of 150 MVA (transformer 115/21 kV, 16 %; generator 21 kV,
`x"d` 0.14) at a 20 kV bus. Every expected value is computed in the test
from the formulas above, in ohm.

| Case | Result |
|---|---|
| The four factors from the data | `K_S` 0.995975, `K_G,S` 1.024447, `K_SO` 0.905247, `K_G,SO` 0.975664 |
| Three-phase faults at the three buses, highest and lowest currents, with and without a tap changer | 11.087 kA at the transformer's high-voltage bus, 49.525 kA at the generator's bus (highest, with a tap changer); to 1e-12 |
| Every network writes the rows of its own faults and no others | each network names the same networks as needed; a fault solved in the wrong network is written as NaN, not as a number, in the bus table and in the branch tables, for three-phase and unbalanced faults |
| A line-to-earth fault outside the unit (YNd, 10 ohm at the neutral) | 7.352 kA; `K_S` on the transformer's zero-sequence impedance, none on the 10 ohm |
| A line-to-earth fault at the generator's bus, the generator's neutral earthed through 1000 ohm | 13.34 A, `sqrt(3) c U_rG / \|2 Z1 + Z0\|` with the network of that bus |
| The same with 2 ohm of reactance at the neutral and 0.02 + 0.2j ohm of the generator's own, at its bus and at a bus 2 km away | 5.933 kA at its bus, with `K_G,S` on the generator's own impedance; 2 km away with `K_S` on it; none on the 2 ohm. Without the factor the first would be larger by 7.3e-4 |
| Two units at one bus | node equations of two buses: each generator and each transformer its own factor |
| Two units at one 110 kV bus, each generator at a bus of its own | three networks; at the bus of one generator that unit is inside (`K_G,S`, or `K_G,SO` with 10.5 kV at a bus of 10 kV) and the other outside |
| A generator that is no unit at the bus of the unit's generator, rated 21 and 20.5 kV, the bus called 20 and 21 kV, both cases | 54.142 kA whatever the bus is called: the unit's 49.525 kA and the generator's own 4.619 kA, as complex numbers |
| The unit with its generator at 0.69 kV, tolerances of 6 % and 10 %, both cases | `c_max` of the generator's bus in `K_S` and `K_G,S`: 1.05 with 6 % |
| A generator that is no unit at a bus of its own, 2 km from the bus of the unit's generator, both cases | 53.576 kA at the unit's bus and 18.922 kA at its own: in the network of a fault at the unit's bus too, its `K_G` has the nominal voltage of its own bus |
| The peak current by method C at the transformer's high-voltage bus and at the generator's | the fictitious resistance of the generator has the factor of the network of the fault |
| The peak current by method C at the generator's bus with a generator of 20.5 kV that is no unit there | κ = 1.828028, 140.260 kA: the fictitious resistance of that generator has its `K_G` with the voltage of the fault. With `K_G` of the nominal voltage κ would be smaller by 3.3e-5 |
| A unit that is not complete: the transformer or the generator out of service, a marked transformer nobody names | what is left is calculated; by hand |
| A network without units | one network; the same problem whatever `variant` is asked for |
| Refusals | each by its message, with element and column; and each once for either of two units whose generators are labelled 7 and 3 and whose transformers 5 and 9: the message has the label of the unit it is about, not its position and not the other unit's |

### Against pandapower

`python/tests/test_power_station_units.py`. The network built for it has
two units (one with a tap changer, a neutral reactor and an auxiliary
transformer with a motor behind it; one without a tap changer, with
`p_T` and `p_G`), a network transformer, a line at 20 kV, a motor and a
generator that is no unit. Its unit transformers are YNd and Yd.

| What | Result |
|---|---|
| Three-phase and line-to-line faults at every bus, highest and lowest, `ip` by three methods, `ith`, with fault impedance and 6 % tolerance | equal, below 1e-9 |
| Line-to-earth faults at every bus but those of the units' generators | equal, below 1e-9, without the generator that is no unit; with it, once pandapower's impedance at every generator (below) is given to perunit as rows of `net.earthing` |
| Eight arrangements: with and without a tap changer, rated voltages on and off the nominal ones, `p_G`, `p_T`, `cos φ` = 1, the generator out of service, a marked transformer nobody names; three kinds of fault, both cases | equal, below 1e-9 |
| The unit transformer out of service, three-phase faults at the buses outside | equal, below 1e-9; at the generator's bus pandapower fails (difference 6 below) |
| A fault behind the auxiliary transformer of a unit | equal: both take the network for faults outside |
| A unit whose generator is at 0.69 kV, tolerances of 6 % and 10 %, three-phase and line-to-line, both cases | equal, below 1e-9 |
| The unit transformer in YNd, Yd, YNy, Dd, Yy, Dy, ZNd, each with four pairs of rated voltages (110/20, 115/21, 115/20, 110/21 kV between buses of 110 and 20 kV): line-to-earth faults at every bus but the generator's, both cases | equal, below 1e-9, with pandapower's impedance at the generator given to perunit |
| The same in Dyn, Yyn, YNyn, ZNyn | equal, below 1e-9, with 110/20 kV and nothing at the neutral; difference 9 otherwise |
| The same transformers without the mark of a unit, at every bus | equal, below 1e-9, in every group and with every rated voltage, but for ZNd and ZNyn off the nominal voltages: there the zigzag at the high-voltage side is a difference of the [S report](S.md), up to 8.4 % of the zero-sequence resistance at the high-voltage bus |
| A feeder or a motor at the bus of a unit's generator: three-phase and line-to-line, both cases, `ip` by method B | equal, below 1e-9; `ip` and `ith` by method C are those of M2S difference 2 (below) |
| Branch tables for a fault outside the units, six buses, both cases | equal |
| 60 random networks with one or two units, three-phase, every column of `res_bus_sc` | equal, below 1e-9, but for `skss_mw` at the generators' buses where a converter feeds (difference 4 below); more than 40 generator buses among them |
| 40 random networks, branch tables for a fault outside the units | equal on those pandapower calculates (at least 25) |
| 60 random networks with units and zero-sequence data, line-to-earth and line-to-line, both cases | equal, below 1e-8; line-to-earth without the generators' buses |
| The rows of one run are those of a run per bus, for four kinds of fault | to 1e-12 |
| Two units whose generators are labelled 7 and 3 and whose transformers 5 and 9 (labels that are no positions), three-phase highest and line-to-line lowest | equal, below 1e-9 |
| The values of `oltc` and `pt_percent` in a network without units | identical tables |

*Added 2026-12-23: since that day the thermal current is perunit's own
above a peak factor of 1.99 and under method B (differences 14 and 15 of
the [M2S report](M2S.md#where-perunit-differs-from-pandapower-on-purpose)).
Where a row above says that `ith` equals pandapower's, with `ip` "by
three methods", that holds for pandapower's thermal currents put right
for these two differences (`python/tests/thermal_current.py`), which is
how the tests compare them now. `ip` is what it was.*

The random generators (`python/tests/random_sc_networks.py`,
`random_sequence_networks.py`) draw units only when asked to
(`what=("power station units",)`), from a random stream of their own:
the networks of every seed that existing tests use are what they were.
The unit transformers they draw are YNd or Yd.

### The network of IEC TR 60909-4

`python/tests/test_iec60909_4.py`, ported from pandapower's test file of
the same name under its licence (commit and SHA-256 of the file in the
head of the test). The networks are typed from the data of that file;
the expected values are those it quotes.

What was set beyond the upstream data, and why:

- **Phase shifts of 150 degrees** on the two unit transformers (YNd, Yd)
  and on the delta windings of the four three-winding transformers.
  Upstream leaves them at zero, and writes the clock number 5 into
  `shift_degree` of one transformer. perunit reads the phase shift for
  unbalanced faults and refuses one that contradicts the vector group;
  clock number 5 is 150 degrees. A three-phase fault does not read them.
- **The reactor of 100 ohm** at the 10 kV neutral of T6 (`Yynd`), which
  upstream mentions in a comment and pandapower cannot express: a row of
  `net.earthing` with `element_type="trafo3w"`, `side="mv"`,
  `xn_ohm=100` (ADR-0010, amendment 1).

#### Where the quoted values come from

As far as the file says and the numbers show. The file was read as
data; pandapower's output is that of version 3.5.6 on the networks of
the test.

| Quoted values | How many | What the file says of their source | pandapower's own output, to the digits quoted |
|---|---:|---|---|
| The smaller networks and the complete one without its motors: lists named `ikss_pf`, `ip_pf` | 50 | the name; what `pf` stands for is not said. The file names PowerFactory once, in a comment on the impedance of an extended ward, which is in none of these networks | 37 rounded, 9 more cut off after the last digit, 4 not (the peak currents of the two units) |
| The complete network, three-phase highest and lowest, line-to-line: lists named `ikss`, `ip_standard_kappa_c`, `skss`, `ikss_min`, `ip` | 68 | nothing | 66 rounded, 2 cut off (26751.5176 MW quoted as 26751.51; 11.758695 kA as 11.7586) |
| The complete network, line-to-earth: `ikss`, `ip`, in a test that is skipped upstream | 20 | nothing | the eight currents away from the 10 kV buses, rounded (pandapower without the reactor). Not the two at the 10 kV buses, where pandapower has 25.5 and 19.0 kA; not the ten peak currents, which pandapower does not write for this fault |

What follows from it:

- **The 68 values are no evidence beyond the comparison with
  pandapower**, which the tests make directly and to 1e-9.
- **The 50 values named `_pf`** may be another program's. The name is
  the only sign of it; 46 of them are also what pandapower gives.
- **The two currents at the 10 kV buses with the reactor** are the only
  quoted initial currents of the complete network that pandapower does
  not give. perunit's are calculated by hand in a test. Where the quoted
  ones come from is not said.
- The quoted peak currents of the line-to-earth faults are, at B1 to
  B7, the factor of the three-phase fault at the same bus times
  `sqrt(2)` times the quoted current, as perunit's are.
- None of the values is a figure of the technical report itself.

#### The tables

Buses are named as upstream names them; the nominal voltage in kV is in
brackets. HG1 and HG2 are the buses of the generators of the two units.
"Difference" is perunit less the quoted value. The quoted currents have
four decimals, so 5e-5 kA of a difference can be rounding.

**Three-phase faults, highest currents** (upstream: `3ph`; tolerance
there 1e-3 kA, 1e-2 MW)

| Bus | `ikss_ka` quoted | perunit | difference | `ip_ka`, method C, quoted | perunit | difference | `skss_mw` quoted | perunit | difference |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B1 (380) | 40.6447 | 40.644726 | +2.6e-05 | 100.5677 | 100.567661 | -3.9e-05 | 26751.51 | 26751.5176 | +7.6e-03 |
| B2 (110) | 31.7831 | 31.783059 | -4.1e-05 | 80.6079 | 80.607943 | +4.3e-05 | 6055.49 | 6055.4861 | -3.9e-03 |
| B3 (110) | 19.6730 | 19.672956 | -4.4e-05 | 45.8111 | 45.811116 | +1.6e-05 | 3748.20 | 3748.2015 | +1.5e-03 |
| B4 (110) | 16.2277 | 16.227656 | -4.4e-05 | 36.8427 | 36.842717 | +1.7e-05 | 3091.78 | 3091.7837 | +3.7e-03 |
| B5 (110) | 33.1894 | 33.189413 | +1.3e-05 | 83.4033 | 83.403310 | +1.0e-05 | 6323.43 | 6323.4324 | +2.4e-03 |
| B6 (10) | 37.5629 | 37.562881 | -1.9e-05 | 98.1434 | 98.143364 | -3.6e-05 | 650.61 | 650.6082 | -1.8e-03 |
| B7 (10) | 25.5895 | 25.589465 | -3.5e-05 | 51.6899 | 51.689941 | +4.1e-05 | 443.22 | 443.2225 | +2.5e-03 |
| B8 (30) | 13.5778 | 13.577772 | -2.8e-05 | 36.9227 | 36.922676 | -2.4e-05 | 705.52 | 705.5217 | +1.7e-03 |
| HG1 (20) | 52.4438 | 52.443806 | +6.1e-06 | | | | 1816.71 | 1816.7067 | -3.3e-03 |
| HG2 (10) | 80.5720 | 80.572048 | +4.8e-05 | | | | 1395.55 | 1395.5488 | -1.2e-03 |

Largest difference 4.8e-5 kA, 7.6e-3 MW (3e-7 of the value). perunit
and pandapower differ by at most 1.5e-13 relative in every column. The
values at HG1 and HG2 are those of the voltage `c U_rG / sqrt(3)` at a
generator's bus: with the nominal voltage of the bus they would be 49.95
and 76.74 kA. The quoted values there are pandapower's own, so this
shows that pandapower has that voltage too, and no more.

The same ten currents are quoted for the network whose transformers are
marked and whose generators name none, after pandapower's
`detect_power_station_unit` has found the units (upstream:
`3ph_ps_trafo_flag`): perunit reads what that function writes and gives
the same table.

**Three-phase faults, lowest currents** (upstream: `3ph_min`; lines at
80 °C, a tenth of the feeders' short-circuit power)

| Bus | `ikss_ka` quoted | perunit | difference |
|---|---:|---:|---:|
| B1 (380) | 5.0257 | 5.025745 | +4.5e-05 |
| B2 (110) | 12.0645 | 12.064473 | -2.7e-05 |
| B3 (110) | 10.2108 | 10.210768 | -3.2e-05 |
| B4 (110) | 9.3820 | 9.381985 | -1.5e-05 |
| B5 (110) | 11.6761 | 11.676143 | +4.3e-05 |
| B6 (10) | 27.7655 | 27.765459 | -4.1e-05 |
| B7 (10) | 18.3930 | 18.392982 | -1.8e-05 |
| B8 (30) | 10.9024 | 10.902359 | -4.1e-05 |
| HG1 (20) | 44.4310 | 44.431025 | +2.5e-05 |
| HG2 (10) | 67.8216 | 67.821605 | +5.5e-06 |

**Line-to-line faults** (upstream: `2ph`; tolerance there 1e-3 kA,
1e-1 MW)

| Bus | `ikss_ka` quoted | perunit | difference | `ip_ka` quoted | perunit | difference | `skss_mw` quoted | perunit | difference |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B1 (380) | 35.1994 | 35.199365 | -3.5e-05 | 87.0941 | 87.094149 | +4.9e-05 | 7722.50 | 7722.4979 | -2.1e-03 |
| B2 (110) | 27.5249 | 27.524937 | +3.7e-05 | 69.8085 | 69.808527 | +2.7e-05 | 1748.07 | 1748.0683 | -1.7e-03 |
| B3 (110) | 17.0373 | 17.037280 | -2.0e-05 | 39.6736 | 39.673590 | -9.5e-06 | 1082.01 | 1082.0126 | +2.6e-03 |
| B4 (110) | 14.0536 | 14.053562 | -3.8e-05 | 31.9067 | 31.906729 | +2.9e-05 | 892.52 | 892.5211 | +1.1e-03 |
| B5 (110) | 28.7429 | 28.742874 | -2.6e-05 | 72.2294 | 72.229385 | -1.5e-05 | 1825.42 | 1825.4177 | -2.3e-03 |
| B6 (10) | 32.5304 | 32.530409 | +9.3e-06 | 84.9946 | 84.994646 | +4.6e-05 | 187.81 | 187.8144 | +4.4e-03 |
| B7 (10) | 22.1611 | 22.161127 | +2.7e-05 | 44.7648 | 44.764802 | +2.1e-06 | 127.95 | 127.9473 | -2.7e-03 |
| B8 (30) | 11.7586 | 11.758695 | +9.5e-05 | 31.9760 | 31.975975 | -2.5e-05 | 203.67 | 203.6666 | -3.4e-03 |
| HG1 (20) | 45.4177 | 45.417668 | -3.2e-05 | 118.0221 | 118.022070 | -3.0e-05 | 524.44 | 524.4381 | -1.9e-03 |
| HG2 (10) | 69.7774 | 69.777440 | +4.0e-05 | 182.1389 | 182.138910 | +9.8e-06 | 402.86 | 402.8602 | +2.4e-04 |

Equal to pandapower below 1e-9 at every bus.

**Line-to-earth faults** (upstream: `1ph`, a test that is skipped there
with the remark "1ph gen-close sc calculation still under develop";
tolerance there 1e-4 kA). perunit with the reactor of 100 ohm:

| Bus | `ikss_ka` quoted | perunit | difference | `ip_ka` quoted | perunit | difference |
|---|---:|---:|---:|---:|---:|---:|
| B1 (380) | 24.6526 | 24.652614 | +1.4e-05 | 60.9982 | 60.998216 | +1.6e-05 |
| B2 (110) | 15.9722 | 15.972216 | +1.6e-05 | 40.5086 | 40.508607 | +7.0e-06 |
| B3 (110) | 10.4106 | 10.410564 | -3.6e-05 | 24.2424 | 24.242395 | -4.7e-06 |
| B4 (110) | 9.0498 | 9.049797 | -2.9e-06 | 20.5464 | 20.546351 | -4.9e-05 |
| B5 (110) | 17.0452 | 17.045200 | -3.6e-07 | 42.8337 | 42.833722 | +2.2e-05 |
| B6 (10) | 0.06337 | 0.0633508 | -1.9e-05 | 0.1656 | 0.1655215 | -7.9e-05 |
| B7 (10) | 0.0633 | 0.0633037 | +3.7e-06 | 0.1279 | 0.1278715 | -2.8e-05 |
| B8 (30) | 0 | 0 | 0 | 0.0 | 0 | 0 |
| HG1 (20) | 0.0001 | 0 | -1.0e-04 | 0.00025 | 0 | -2.5e-04 |
| HG2 (10) | 0.0001 | 0 | -1.0e-04 | 0.00033 | 0 | -3.3e-04 |

- **B1 to B5**: the reactor does not reach them. perunit equals
  pandapower there to 3e-15 without the reactor, and the values with it
  are the same to 1e-12. The neutral of T1 (22 ohm) is in these values:
  the transformer's zero-sequence impedance has `K_S`, the 22 ohm have
  no factor.
- **B6 and B7, the 10 kV buses**: 0.0634 and 0.0633 kA with the
  reactor. At B6 perunit is 1.9e-5 kA (0.03 %) below the quoted
  0.06337, which is more than the rounding of that value and is not
  explained, and its peak current is 0.05 % below the quoted one; at B7
  both are within the rounding. The current is that of
  the reactor: `sqrt(3) c Un / |2 Z1 + Z0|` with `Z0 = 3 · 100j` ohm
  and the zero-sequence impedance of T6 between its 10 kV winding and
  its delta, which a test of its own calculates by hand; 6.3 kV stand
  across the reactor. Without the reactor the neutral is earthed
  directly and the currents are 25.485 and 19.049 kA in perunit and in
  pandapower; pandapower's are larger by 1.2e-6 and 6.9e-7 relative
  because of the impedance it puts between every generator's bus and
  earth (below; G3 is at B6); with G3 out of service the two agree below
  1e-9.
- **B8** (30 kV, behind a delta): zero in both.
- **HG1 and HG2, how they are compared**: both are behind the delta of a
  unit transformer and no neutral is earthed there, so no zero-sequence
  current returns. perunit gives exactly zero, with `zero_path` 0, and
  the test asserts that. Upstream quotes 0.0001 kA, a tenth of an
  ampere, and peak currents of 0.00025 and 0.00033 kA, and does not say
  where they come from. pandapower has 0.000067 and 0.000135 kA there,
  through the impedance of 1000 (1 + j) per unit on 1 MVA that it puts
  between every generator's bus and earth in the zero sequence (400 and
  100 kilohm (1 + j) at these two buses), and both round to what is
  quoted. The difference from the quoted values is 0.0001 kA, which is
  upstream's tolerance, and it is stated, not hidden in a tolerance.
- **Peak currents**: pandapower writes none for this fault. perunit's
  are those of the three-phase factor at the same bus.

**Without the motors** (upstream: `3ph_without_motor`)

| Bus | `ikss_ka` quoted | perunit | difference | `ip_ka`, method C, quoted | perunit | difference |
|---|---:|---:|---:|---:|---:|---:|
| B1 (380) | 40.6347 | 40.634787 | +8.7e-05 | 100.5427 | 100.542735 | +3.5e-05 |
| B2 (110) | 31.6635 | 31.663493 | -7.0e-06 | 80.3509 | 80.350966 | +6.6e-05 |
| B3 (110) | 19.6231 | 19.623092 | -7.6e-06 | 45.7157 | 45.715723 | +2.3e-05 |
| B4 (110) | 16.1956 | 16.195601 | +9.3e-07 | 36.7855 | 36.785478 | -2.2e-05 |
| B5 (110) | 32.9971 | 32.997114 | +1.4e-05 | 82.9406 | 82.940600 | -2.8e-07 |
| B6 (10) | 34.3559 | 34.355953 | +5.3e-05 | 90.6143 | 90.614306 | +6.4e-06 |
| B7 (10) | 22.2762 | 22.276200 | -2.5e-07 | 43.3826 | 43.382608 | +8.5e-06 |
| B8 (30) | 13.5726 | 13.572642 | +4.2e-05 | 36.9103 | 36.910301 | +1.2e-06 |

**The smaller networks**, three-phase, highest currents

| Network (upstream test) | Bus | `ikss_ka` quoted | perunit | difference | `ip_ka`, method C, quoted | perunit | difference |
|---|---|---:|---:|---:|---:|---:|---:|
| meshed, no generator (`3ph_small_without_gen`; in the suite since M2S) | B1 (380) | 40.3390 | 40.339017 | +1.7e-05 | 99.7374 | 99.737370 | -3.0e-05 |
| | B2 (110) | 28.4130 | 28.413085 | +8.5e-05 | 72.6580 | 72.658019 | +1.9e-05 |
| | B3 (110) | 14.2095 | 14.209539 | +3.9e-05 | 32.1954 | 32.195386 | -1.4e-05 |
| | B5 (110) | 28.7195 | 28.719529 | +2.9e-05 | 72.1443 | 72.144306 | +6.1e-06 |
| | B8 (30) | 13.4191 | 13.419146 | +4.6e-05 | 36.5036 | 36.503649 | +4.9e-05 |
| meshed, with the unit G2, T2 (`3ph_small_with_gen`) | B1 (380) | 40.4754 | 40.475421 | +2.1e-05 | 100.1164 | 100.116406 | +5.9e-06 |
| | B2 (110) | 29.8334 | 29.833385 | -1.5e-05 | 76.1134 | 76.113439 | +3.9e-05 |
| | B3 (110) | 16.1684 | 16.168436 | +3.6e-05 | 37.3576 | 37.357605 | +5.2e-06 |
| | B5 (110) | 30.3573 | 30.357287 | -1.3e-05 | 76.2689 | 76.268861 | -3.9e-05 |
| the unit G2, T2 alone (`3ph_small_gen_only`) | B3 (110) | 1.9755 | 1.975593 | +9.3e-05 | 5.2316 | 5.231698 | +9.8e-05 |
| | HG2 (10) | 39.5042 | 39.504209 | +8.8e-06 | 104.1085 | 104.108532 | +3.2e-05 |
| two units and a line (`3ph_2gen`) | B3 (110) | 4.2821 | 4.282115 | +1.5e-05 | 11.1157 | 11.112665 | -3.0e-03 |
| | B4 (110) | 4.4280 | 4.428073 | +7.3e-05 | 11.6306 | 11.624686 | -5.9e-03 |
| | HG1 (20) | 39.1090 | 39.109054 | +5.4e-05 | 102.7821 | 102.760773 | -2.1e-02 |
| | HG2 (10) | 57.8129 | 57.812959 | +5.9e-05 | 151.5569 | 151.542437 | -1.4e-02 |
| the same without units, one generator (`3ph_2gen_no_ps_detection`) | B3 (110) | 1.8460 | 1.846048 | +4.8e-05 | | | |
| | B4 (110) | 1.6715 | 1.671474 | -2.6e-05 | | | |
| | HG1 (20) | 6.8953 | 6.895275 | -2.5e-05 | | | |
| | HG2 (10) | 39.5042 | 39.504209 | +8.8e-06 | | | |

- **The peak currents of the two units and a line** are the four values
  that are not reproduced within 1e-4 kA: perunit is lower by 0.003 to
  0.021 kA, at most 0.05 % (at B4). Upstream compares them with a
  tolerance of 0.1 kA under a note "TODO: Check this". pandapower gives
  perunit's four values (1.3e-15 relative). The initial currents of the
  same network agree within 7.3e-5 kA, so the difference is in the
  factor of the peak current only. Not explained; the test holds them
  to 0.025 kA and says so. These four are the only values in a list
  named `_pf` that pandapower does not give to the digits quoted or cut
  off after them.
- **The unit alone** is the plainest case of `K_SO` (1.9756 kA at
  110 kV) and of `K_G,SO` with the generator's voltage (39.504 kA at its
  bus). The quoted 1.9755 and 5.2316 are pandapower's 1.975593 and
  5.231698 cut off, not rounded.

In all, 138 quoted values: 110 currents within 1e-4 kA (11 of them
differ by more than the 5e-5 kA that rounding explains, the largest by
9.8e-5 kA), 20 powers within 7.6e-3 MW; four peak currents within
0.022 kA; four values at the generators' buses for a line-to-earth
fault where 0.0001 kA or its peak is quoted and perunit has zero. Where
pandapower calculates the same network, it and perunit agree below
1e-9. Ten of the 11 are pandapower's output cut off where rounding would
have raised the last digit; the eleventh is the peak current at B6 with
the reactor. The initial current there, quoted with five decimals, is
missed by 1.9e-5 kA (above).

**Upstream tests and lists that are not here**, and why:

| Upstream | Why not |
|---|---|
| `3ph_small_with_gen_xward` | an extended ward feeds the fault in pandapower; perunit leaves ward equivalents out of a fault ([M2S](M2S.md), difference 3), so it would give the numbers of the network without it |
| the breaking currents `ib`, `ib_pf` that upstream lists and does not assert | perunit does not calculate the breaking current |
| `kappa_pf` (`3ph_small_with_gen`) and `kappa` (`3ph_small_gen_only`), listed and not asserted | they are `ip / (sqrt(2) ikss)` of the quoted values of the same test, to the four decimals given, so they say nothing those values do not |
| a second list `ikss_min` in `3ph_min`, commented out | not what perunit or pandapower gives for the lowest currents: larger at nine of the ten buses, by up to 0.54 kA (28.3052 against 27.7655 kA at B6). The file does not say what it was |
| `detect_power_station_units` | a test of pandapower's function that finds the units: no calculation. perunit has no such function; what pandapower's writes is read in `3ph_ps_trafo_flag` |
| `sc_on_line` | a fault on a line, which perunit does not offer; upstream asserts nothing |
| `vde_232` | upstream calculates and asserts nothing. As typed there, the generator names a transformer that is not marked `power_station_unit`: perunit refuses it by name (difference 7 below). With the mark, perunit equals pandapower for three-phase and line-to-line faults at both buses and for a line-to-earth fault at the 110 kV bus. In the test, as a refusal and as a comparison with pandapower |

**The peak currents that upstream lists as "Ip for kappa B"** (a list
named `ip_pf`), as information. Upstream does not assert them, and no
test here does. They are not those of method B as perunit and pandapower
have it (1.15 times the factor of `R/X` at the fault, limited): at seven
of the ten buses they are the currents of `R/X` at the fault without the
1.15, at the two generators' buses they are those of method C, and at B2
they are neither.

| Bus | quoted | perunit, `R/X` at the fault (`topology="radial"`) | | perunit, method C | | perunit, method B | |
|---|---:|---:|---:|---:|---:|---:|---:|
| B1 (380) | 100.5766 | 100.5766 | +0.000 % | 100.5677 | -0.009 % | 114.9606 | +14.30 % |
| B2 (110) | 80.8249 | 80.5120 | -0.387 % | 80.6079 | -0.268 % | 89.8961 | +11.22 % |
| B3 (110) | 45.8249 | 45.8249 | -0.000 % | 45.8111 | -0.030 % | 52.6986 | +15.00 % |
| B4 (110) | 36.8041 | 36.8041 | +0.000 % | 36.8427 | +0.105 % | 42.3247 | +15.00 % |
| B5 (110) | 83.6266 | 83.6265 | -0.000 % | 83.4033 | -0.267 % | 93.8738 | +12.25 % |
| B6 (10) | 99.1910 | 99.1910 | +0.000 % | 98.1434 | -1.056 % | 106.2439 | +7.11 % |
| B7 (10) | 51.3864 | 51.3864 | +0.000 % | 51.6899 | +0.591 % | 59.0944 | +15.00 % |
| B8 (30) | 36.9201 | 36.9201 | +0.000 % | 36.9227 | +0.007 % | 38.4037 | +4.02 % |
| HG1 (20) | 136.2801 | 141.4299 | +3.779 % | 136.2801 | +0.000 % | 148.3335 | +8.84 % |
| HG2 (10) | 210.3159 | 213.3801 | +1.457 % | 210.3159 | -0.000 % | 227.8922 | +8.36 % |

What this says about method B in perunit: nothing. What the quoted
column is cannot be told from the file.

### Absurd values of a unit

What perunit does when one value of a unit is off by any number of
orders of magnitude, measured on 2026-12-23 for the closing of this
work. The scripts are not in the repository. The reference is a
calculation of its own in exact rational arithmetic: the formulas of
this report written again, every value taken as the exact value of its
double, the linear algebra in fractions, roots, exponentials and
logarithms to 60 digits. On sane values it confirms every cell of every
table perunit writes for the network, to 1e-11 (176 calls).

The network is the example, with one unit and with a second unit at a
bus of its own. One value at a time is set to 10^e for e from -300 to
300 in steps of two, to zero and to negative numbers: `xdss_pu`,
`pg_percent`, `vn_kv`, `cos_phi`, `sn_mva` of the generator, `vn_hv_kv`,
`vn_lv_kv`, `vk_percent`, `sn_mva` of the transformer; with and without
a tap changer; the four kinds of fault, highest and lowest currents; all
buses with `ip` and `ith` by method C and by method B, and the faults at
the generator's bus and at the transformer's high-voltage bus with the
branch tables.

| Outcome | Calls, the value in the first unit | In the second of two (e in steps of ten) |
|---|---:|---:|
| refused by name, with element and column | 177 424 | 20 288 |
| calculated, every cell within 1e-6 of the exact value | 132 036 | 14 212 |
| calculated, a cell further off | 24 316 | 2 364 |
| refused by the solver, which names nothing | 1 072 | 0 |
| together | 334 848 | 36 864 |

"Within 1e-6" is 1e-6 of the current of the fault for a cell of the bus
table and of the largest current of the branch for a cell of a branch
table, the tolerance of the conformance tests; two currents within
2e-9 kA of each other count as equal, since the branch tables take what
is below 1e-10 p.u. for zero. A cell that is small beside the fault's
current can so be confirmed and still be off by more than 1e-6 of
itself: with `trafo.vn_hv_kv = 1e-4` and a tap changer, 7.6926e-6 kA is
written at the transformer's high-voltage side for 7.6941e-6 kA.

**Refused by name.** A value that is no value (zero or below, `cos_phi`
outside 0 to 1, `pg_percent` at or below -100, `vkr_percent` above the
magnitude of `vk_percent`) by its own column. One value below zero is
calculated: a negative `vk_percent` whose magnitude is at least
`vkr_percent` is a negative reactance, in perunit as in pandapower
(-16 % in the example: 40.150, 31.068 and 34.914 kA at the three buses
in both, for 23.233, 11.087 and 49.525 kA with 16 %). A value that leaves a factor that is no
number above zero, or the unit's transformer no usable impedance with
the factor, by `gen[i].power_station_trafo`; one that leaves the
generator no usable impedance by `gen[i].bus` (a refusal of every
source, older than this work). With the value in the second unit the
refusals name `gen[1]` and `trafo[1]`.

What the closing changed, counted in a first run in steps of ten
decades (73 728 calls) on the code before it and after it: the 448
calls that ended in the solver's `ybus_equivalent_frequency holds a
value that is not finite` (`xdss_pu` from 1e154 to 1e161 and its like)
are refusals by name now; so are the 1 888 that said `trafo[0] has no
series impedance` where the factor had made the impedance zero; and 80
calls, faults at the generator's bus alone, which were calculated
before in the one network of the unit that such values leave usable,
are refused by name too, since the refusal does not depend on the bus
that is asked for. 80 more, faults at the generator's bus with
`gen.vn_kv = 1e80`, were refused by `gen[0].bus` and are refused by
`gen[0].power_station_trafo` now. Every other call ended as before, with
the same numbers or the same words.

**Calculated and confirmed**, around the sane value of every column:

| Column | every cell confirmed | a cell not confirmed | refused by name |
|---|---|---|---|
| `gen.xdss_pu` (0.14) | 1e-160 to 1e8 | 1e10 to 1e152 | up to 1e-162 (the generator); from 1e154 |
| `gen.pg_percent` (0) without a tap changer | above -100 to 1e10 | 1e12 to 1e154 | -100 and below; from 1e156 |
| `gen.pg_percent` with one, where it is not read | every value above -100 | | -100 and below |
| `gen.vn_kv` (21) with a tap changer | 1e-76 to 1e-10, 1e-6 to 1e6 | 1e-8; 1e8 to 1e76 | up to 1e-78; from 1e78 |
| `gen.vn_kv` without one | 1e-78 to 1e-10, 1e-6 to 1e6 | 1e-8; 1e8 to 1e154 | up to 1e-154; from 1e156. From 1e-152 to 1e-80 and from 1e80 every call with the generator's bus among its faults, by `gen[0].bus`: the generator has no usable impedance in the network of that bus. The other calls there are confirmed in the lower band and not in the upper one |
| `gen.sn_mva` (150) | 1e-152 to 1e162 | | up to 1e-154; from 1e164 (the generator) |
| `gen.cos_phi` (0.85) | 0 to 1 | | everything else |
| `trafo.sn_mva` (150) | 1e-152 to 1e10 | 1e12 to 1e154 | up to 1e-154; from 1e156 |
| `trafo.vk_percent` (16) | 0.5 to 1e154; -1e10 to -1, a negative reactance | | a magnitude below `vkr_percent` (0.5), zero with it; from 1e156 (1e158 without a tap changer); -1e300 |
| `trafo.vn_hv_kv` (115) with a tap changer | 1e-4 to 1e10 | 1e-74 to 1e-6; 1e12 to 1e78 | up to 1e-76; from 1e80 |
| `trafo.vn_hv_kv` without one | 1e-4 to 1e10 | 1e-150 to 1e-6; 1e12 to 1e154 | up to 1e-154; from 1e156 |
| `trafo.vn_lv_kv` (21) with a tap changer | 1e-2 to 1e40 | 1e-36 to 1e-4 | up to 1e-38; from 1e42 |
| `trafo.vn_lv_kv` without one | 1e-2 to 1e52 | 1e-48 to 1e-4 | up to 1e-50; from 1e54 |

The edges are known to the two decades of the step. One was narrowed:
`xdss_pu` is refused from 3.0e153 with a tap changer and from 3.1e153
without one; there the admittance of the transformer passes 1.34e154
p.u., the root of the largest double, and the impedance that the matrix
for method C takes back from it is none. Two units give the same bands
but for one value (`pg_percent = 1e12` is confirmed), and the solver's
refusals besides.

**Calculated and not confirmed: the numbers are not those of the
formulas.** This was not known before this measurement, and it is not
fixed. With `xdss_pu` of the first unit going up, with a tap changer
(`K_S` is about 1.9 / `xdss_pu`), the largest relative difference of a
cell from the exact value:

| `xdss_pu` | 1e2 | 1e4 | 1e6 | 1e8 | 1e9 | 1e10 | 1e12 | 1e14 | 1e16 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| bus tables | 5.4e-15 | 1.3e-12 | 1.1e-10 | 6.8e-9 | 1.9e-7 | 1.8e-6 | 2.5e-5 | 6.9e-3 | 0.52 |
| branch tables | 5.4e-15 | 1.3e-12 | 2.1e-9 | 1.6e-7 | 3.4e-6 | 1.7e-5 | 1.4e-3 | 0.14 | 12 |

From 1e16 no digit is right: with `xdss_pu = 1e140`, perunit writes
4.6e124 kA at the transformer's high-voltage bus where the formulas give
8.871 kA. And a number can come out that is not finite: in a count of
its own (three-phase and line-to-earth faults, highest currents, 59 136
calls), 444 calls, in 131 of 9 856 sets of values, return a peak current
that is infinite or NaN, in the bus table and 198 of them in the line
table too; no other number came out not finite. All of them are with
`xdss_pu`, `gen.vn_kv` or `trafo.sn_mva` between 1e16 and 1e154, or
`trafo.vn_lv_kv` at 1e-26.

*Added 2026-12-23: what the decision of that day on the thermal current
makes of such a factor (M2S report, difference 14). Where the peak
factor is infinite or above 2, the factor `m` is 2 and `ith_ka` is
`sqrt(3) ikss_ka`, finite, whatever `ip_ka` is; until then it was
`ikss_ka`. Where the peak factor is NaN, `ith_ka` is NaN, as before.
Unit tests of `perunit-compile` hold both. The calls of this section
were not run again. A factor above 2 or without bound is not only what
absurd values give: a network of ordinary values has one wherever the
reactance at the fault is below zero, behind a series capacitor, and
`sqrt(3) ikss_ka` is a convention there (M2S report, difference 14 and
row 9 of its
[Open against the standard](M2S.md#open-against-the-standard)).*

The formulas of the units are not what goes wrong. The admittance
matrix that the compile layer hands to the solver is right all the way:
for `xdss_pu` from 0.14 to 1e150, with and without a tap changer, every
entry at the two buses of the unit is the value of the formulas to
5e-16 (a test written for this measurement, not in the repository; the
other columns were not checked that way). What is behind the numbers,
each older than this work:

- **Rounding.** With `xdss_pu = 1e10` the factor leaves the transformer
  1.9e-10 of its impedance; its admittance then stands in the matrix
  beside others ten orders of magnitude smaller, and solving in double
  precision loses about as many digits as the admittances are apart.
  The table shows it: the difference grows with the value, about a
  decade for a decade, with no step.
- **The branch tables take a voltage change below 1e-10 p.u. for zero**
  (code of [M2S](M2S.md) and [S](S.md)). Where a unit is nearly a short
  circuit, the voltage changes at its buses are below that while its
  currents are not small. With `pg_percent` going up without a tap
  changer, the branch tables of a line-to-earth fault at the
  transformer's high-voltage bus are right to 1e-15 up to 5e11, where
  the smaller of the two voltage changes is 1.95e-10 p.u., and off by
  88 % at 1e12, where it is 9.7e-11; the bus table stays right to 1e-15.
  The same threshold shows where every current is tiny: with a generator
  rated 1e-8 kV the peak current in the line during a fault at its bus
  is written as 6.1e-9 kA for 3.6e-9 kA.
- **The peak factor by method C** is `1.02 + 0.98 exp(-3 R/X)`, and
  `R/X` of an impedance that rounding has destroyed can be far below
  zero: the peak current then is not finite.

It is not of the units. A network without any: a feeder, 12 km of line,
1 km of a second line of `r = x` ohm per km, and a generator behind it.
With 1e-6 ohm per km perunit is within 5e-10 of the exact currents, with
1e-9 within 9e-7, with 1e-10 within 1e-5, with 1e-12 within 7e-4, with
1e-16 it gives 640 kA for 25.2 kA, at 1e-100 the solver refuses the
matrix as singular and at 1e-160 as not finite. pandapower 3.5.6 on the
same networks: 1e-10, 8e-7, 4e-5 at 1e-6, 1e-10 and 1e-12 ohm per km,
and 1.7e17 kA at 1e-16. So an impedance that is ten or more orders of
magnitude from its neighbours gives numbers that cannot be trusted, in
perunit as in pandapower, whichever element it is in; a unit adds one
more way to make such an impedance, out of a value that is absurd in a
generator.

**Refused by the solver.** `the network cannot be solved for a fault, no
source feeds a part of it: the matrix is singular`, in 44 of the 10 464
sets of values: with two units, `xdss_pu`, `gen.vn_kv` or
`trafo.sn_mva` of one of them between 1e24 and 1e154. The matrix is not
singular; rounding makes it so. The message names no element, and what
it says of a source is not the cause here.

## Where perunit differs from pandapower, on purpose

Sizes are those of the examples in the tests named; "the example" is the
one-unit network of `tests/power_station_units.rs`.

1. **An off-load tap is what `pt_percent` says, and nothing else.**
   Where `pt_percent` is not given and the transformer has no on-load
   tap changer, pandapower 3.5.6 takes the smaller end of the tap
   changer's range in its place, the lower end with a negative sign:
   taps of ±4 × 2.5 % make `p_T` = -10 %, which raises the unit's
   impedance by 10 %. The range of a tap changer is not a tap in use.
   perunit reads `pt_percent` alone and takes none where it is absent or
   NaN. In the example: 11.130 kA against pandapower's 10.887 kA at the
   transformer's high-voltage bus, 2.2 %; perunit's value is
   pandapower's for the same network with `pt_percent=0`, and is
   calculated by hand
   (`test_an_off_load_tap_is_what_pt_percent_says_and_nothing_else`).
2. **A line-to-earth fault at the bus of a unit's generator sees the
   network of that bus**, as the other faults there do. pandapower takes
   the network for faults outside the unit for it, and the impedance it
   puts between every generator's bus and earth (below; 400 kilohm
   (1 + j) at 20 kV) carries 0.07 A. In perunit a
   generator's neutral is isolated unless `net.earthing` says otherwise:
   the current is zero and `zero_path` is 0. The positive-sequence
   impedance written at that bus differs by 1.9 % in the example. With
   the generator's neutral earthed through 1000 ohm perunit gives
   13.34 A, by hand
   (`test_a_line_to_earth_fault_at_a_generators_bus_sees_the_network_of_that_bus`;
   `a_line_to_earth_fault_at_the_generator_by_hand` in Rust). With 2 ohm
   of reactance there and 0.02 + 0.2j ohm of the generator's own, 5.933 kA
   at its bus and 3.663 kA at a bus 2 km away: the generator's own
   impedance has `K_G,S` in the first and `K_S` in the second, the 2 ohm
   no factor
   (`test_the_zero_sequence_impedance_of_a_units_generator_has_the_factor_of_its_network`;
   `a_line_to_earth_fault_with_the_neutral_of_a_generator_through_a_small_reactance`
   in Rust).
3. **The branch currents of a fault at a generator's bus belong to the
   current of that fault.** pandapower has the generator's voltage in the
   current at the bus and not in the branches: with a generator of 21 kV
   at a bus of 20 kV its branch currents are 20/21 of those the fault it
   reports drives. For a fault at that bus alone with
   `branch_results=True` it stops with a ValueError; the comparison uses
   its table for several faults
   (`test_the_branch_currents_of_a_fault_at_a_generators_bus_belong_to_its_current`).
4. **`skss_mw` at a generator's bus is `sqrt(3) Un I"k`.** pandapower
   multiplies the power there by `U_rG / Un` as a whole and the current
   only in the part the voltage source drives, so where a converter
   feeds the fault and `U_rG` is not `Un` its power is not that of its
   current: larger by `U_rG / Un - 1` of the converter's part, 3e-5 to
   9e-5 of the value in the random networks
   (`test_the_power_at_a_generators_bus_is_that_of_the_current`).
5. **Two units at one bus have each its own factors.** pandapower keeps
   the factors of a unit per bus, so of two units at one generator bus
   one overwrites the other. In the test network, at the feeder, the
   transformers' high-voltage bus and the generators' bus: perunit
   24.537, 13.122, 77.335 kA, pandapower 24.660, 13.341, 79.604 kA
   (0.5 %, 1.7 %, 2.9 %). perunit's by node equations by hand
   (`test_two_units_at_one_bus_have_each_its_own_factor`;
   `two_units_at_one_bus_by_hand` in Rust).
6. **A fault at the generator's bus is calculated when the unit
   transformer is out of service**: the generator with `K_G,S` at its
   rated voltage. pandapower stops with an IndexError for that bus, and
   so for a run over all buses; for the other buses both give the same,
   the generator keeping the factor of its unit
   (`test_the_factors_apply_as_pandapower_has_them_in_every_arrangement`;
   `what_is_left_of_a_unit_that_is_not_complete` in Rust).
7. **A generator that names a transformer which is not marked
   `power_station_unit` is refused.** pandapower gives that transformer
   `K_T` and `K_S` at once: 0.6 % more current at its high-voltage bus
   in the example; in upstream's `vde_232`, which is typed that way,
   16.294 and 53.179 kA where the marked unit has 16.228 and 52.444 kA
   (0.4 % and 1.4 %). perunit names generator and column
   (`test_a_unit_whose_data_do_not_fit_together_is_refused_by_name`;
   `test_a_unit_whose_transformer_is_not_marked_is_refused`).
8. **A generator that is no unit at the bus of a unit's generator has
   its own `K_G`, with the voltage of the fault in it.** `K_G` is made
   so that what a generator feeds into a fault at its terminals is its
   own, `c / c_max · U_rG (1 + x"d sin φ) / (sqrt(3) Z_G)`, whatever the
   nominal voltage (recalled). At the bus of a unit's generator the
   voltage of a fault there is that of the unit's generator, so for that
   fault the other generator's `K_G` has that voltage where the nominal
   voltage of the bus stands; for faults elsewhere it is the plain
   `K_G`. The current at the bus then does not depend on what the bus is
   called. pandapower keeps the factors per bus: the other generator has
   those of the unit, with the reactance and the power factor of the
   unit's machine ([M2S](M2S.md), difference 1, in this place), and
   where its rated voltage is not the unit generator's pandapower takes
   that rated voltage for the fault. In the example with a generator of
   30 MVA, 21 kV, `x"d` 0.2 at the generator's bus: perunit 23.354,
   11.257, 54.142 kA at the three buses, pandapower 23.347, 11.247,
   53.951 kA (0.03 %, 0.09 %, 0.35 %); with that generator rated 20 kV,
   54.373 against pandapower's 51.814 kA (4.9 %). perunit's by hand, as
   the sum of the unit's 49.525 kA and the generator's own 4.619 kA
   (`test_a_generator_that_is_no_unit_at_the_bus_of_a_units_generator_has_its_own_factor`;
   `a_generator_that_is_no_unit_at_the_bus_of_a_units_generator_by_hand`
   in Rust). Found by both reviewers: before, this generator kept the
   nominal voltage in its `K_G` for the fault at the bus too, and the
   current there was 54.373 kA at a bus called 20 kV and 54.142 kA at
   one called 21 kV.
9. **The zero-sequence impedance of a unit transformer, and what is at
   its neutral, are at the winding they belong to.** For a transformer
   that is marked `power_station_unit`, pandapower 3.5.6 converts the
   zero-sequence short-circuit impedance and the impedance at the
   neutral with the rated and the nominal voltage of the high-voltage
   side, in every vector group; without the mark it converts both with
   those of the side they are at. With an earthed star at the
   low-voltage side (Dyn, Yyn, YNyn, ZNyn) that is another number:
   - with rated voltages that are not the nominal ones of the buses,
     the short-circuit impedance is `((U_rTHV / U_nHV) / (U_rTLV / U_nLV))²`
     times what it is: with 115/20 kV between buses of 110 and 20 kV
     9.3 % more. The line-to-earth current is then between 0.90 % below
     pandapower's (Dyn, 110/21 kV, beside the generator's bus) and 0.76 %
     above it (YNyn, 115/20 kV, at the high-voltage bus);
   - an impedance at the neutral of the low-voltage star counts
     `(U_nLV / U_nHV)²` of what it is, a thirtieth between 110 and
     20 kV: with 2 ohm of reactance at the neutral of a Dyn unit
     transformer, pandapower has 7.834 kA beside the generator's bus
     where perunit has 3.602 kA; without the mark both have 3.609 kA.

   In perunit the mark changes the factor of the short-circuit
   impedance, `K_S` for `K_T`, and nothing else. perunit's values by
   hand, in ohm, in 13 cases of Dyn, Yyn and YNyn; pandapower's are
   reproduced by the same calculation with the two conversions above, to
   1e-9
   (`test_the_zero_sequence_of_a_unit_transformer_is_at_the_winding_it_belongs_to`).
   For ZNyn there is no hand calculation: the difference is measured,
   0.08 % to 1.0 % of the zero-sequence resistance beside the
   generator's bus
   (`test_line_to_earth_faults_with_the_unit_transformer_in_every_vector_group`).
   With the mark, pandapower refers an earthed zigzag at the
   high-voltage side with the voltages of that side, as perunit does
   with and without it: ZNd agrees.
   An impedance at the neutral of a YNyn transformer differs with and
   without the mark: that is a difference of the [S report](S.md), not
   of this one. Found by the code review, for YNyn; Dyn, Yyn and the
   neutral came out of following it up.
10. **NaN in `trafo.oltc` is no tap changer.** A flag that is not given
    is off in perunit, in every column of flags, so the unit has `K_SO`.
    pandapower reads the column with `astype(bool)`, which makes NaN
    true, so there the unit has `K_S`: 11.130 against 11.087 kA at the
    transformer's high-voltage bus in the example, 0.4 %. `None` in the
    column, or no column at all, is no tap changer in both. pandapower's
    function that creates a transformer writes `False`, so NaN is in
    tables that were edited or come from elsewhere
    (`test_a_missing_value_in_oltc_is_no_tap_changer`).

Known before and showing here:

- **pandapower's impedance at generators in the zero sequence**
  ([S report](S.md)): 1000 (1 + j) per unit on 1 MVA and the nominal
  voltage of the bus, between the bus of every generator and earth,
  whatever `net.sn_mva` is: 100 kilohm (1 + j) at 10 kV, 400 at 20 kV.
  Not where a feeder is at the same bus. At the 10 kV buses of the
  complete network it is 1.2e-6 of the line-to-earth current; in the
  network built for the comparison it is 2.5e-5 of the zero-sequence
  impedance at the bus of the generator that is no unit. Given to
  perunit as rows of `net.earthing`, the two agree below 1e-9 there
  (`test_pandapowers_impedance_at_a_generator_in_the_zero_sequence`),
  which is how the impedance is known.
- **Differences 1 and 2 of the [M2S report](M2S.md) hold at the bus of a
  unit's generator as at that of any generator.** With a feeder of
  500 MVA or a motor of 10 MW directly at that bus the initial current
  is pandapower's, and the peak and thermal currents by method C are
  not: 1.09 % and 0.29 % lower with the feeder, 0.44 % and 0.12 % with
  the motor, and as much where the generator names no transformer
  (`test_a_feeder_or_a_motor_at_the_bus_of_a_units_generator_is_pandapowers`).
  The network built for the comparison has its motor behind an auxiliary
  transformer, where the two agree. Differences 9 and 11 there
  (asynchronous generators as `sgen`) hold too; they are not tested with
  units.

## What it does not do

- **A unit through a three-winding transformer**, or several generators
  on one unit transformer: `power_station_trafo` names one row of
  `net.trafo`, and a transformer can be named once. A generator joined
  to its transformer by anything but closed switches is refused.
- **A hand calculation for a unit transformer with a zigzag winding**
  (ZNd, ZNyn): compared with pandapower only. An earthed zigzag at the
  low-voltage side is refused, for a unit transformer as for any other
  ([S report](S.md)).
- **Finding the units.** pandapower has a function that marks them;
  perunit reads the columns. What pandapower's function writes can be
  read (tested on the complete network).
- **The factors `K_T,S` and `K_T,SO`**, and a network of its own for a
  fault in the auxiliaries of a unit: see the next section.
- **The breaking current, the steady-state current, the decay near a
  generator**: as in M2S. `ip` and `ith` at a generator's bus are those
  of a fault far from generators.
- **Units in a power flow**: no result changes there; a unit means
  something for a fault only. The two columns that are new,
  `trafo.oltc` and `trafo.pt_percent`, are read with every other column
  in every calculation, though: text in them, or a number in an `oltc`
  column of mixed values, is refused by name by `perunit.runpp` too,
  which before this work did not look at them
  (`test_the_columns_of_a_unit_transformer_are_read_in_every_calculation`).
- **A bound on what is plausible, and right numbers from absurd
  values.** A unit whose values leave the transformer no usable
  impedance is refused by name (`xdss_pu` from about 3e153). One whose
  values are absurd by less is calculated, and from about ten orders of
  magnitude the numbers are not those of the formulas, or the solver
  refuses: [Absurd values of a unit](#absurd-values-of-a-unit). With
  `xdss_pu = 1e10` the largest error is 2e-5; from 1e16 no digit is
  right. This holds for every element, and for pandapower; nothing
  bounds the factor of a unit, and nothing estimates how many digits a
  solution has left. For the project lead, below.

## Open against the standard

Where perunit does what pandapower does, or what was decided for this
work, and it is doubted that IEC 60909-0:2016 says the same. The text was not at
hand; the formulas are recalled. Questions for someone with the standard
open, not established defects.

| # | What perunit does | Doubt | Size |
|---|---|---|---|
| 1 | The unit transformer has no factor for a fault at the generator's bus. Recalled: the standard gives the partial currents of generator and transformer there without a transformer factor, and for a fault at the high-voltage side of the auxiliary transformer the sum with `K_T,S = c_max / (1 - x_T sin φ_rG)` on the unit transformer (`K_T,SO` with `1 / (1 + p_G)`). pandapower applies neither | medium: which of the two faults the bus of the generator stands for is a matter of reading | in the example `K_T,S` = 1.201: the current at the generator's bus would be 47.51 kA, not 49.53 kA, 4.1 % less; the transformer's part alone 11.3 % less |
| 2 | A fault behind an auxiliary transformer at the generator's bus sees the network for faults outside: `K_S` on generator and unit transformer. Recalled: the standard has `K_G,S` and `K_T,S` there. pandapower as perunit | medium | with an auxiliary transformer of 16 MVA, 21/6.3 kV, 8 % (0.8 % resistive) to a bus of 6 kV in the example: 17.19 kA at that bus, 17.08 kA with `K_G,S` and `K_T,S`, 0.7 % less (18.05 and 17.93 kA if the bus is one of 6.3 kV) |
| 3 | The voltage source at a generator's bus is `c U_rG / sqrt(3)`, whatever the nominal voltage of the bus, for every kind of fault and for the branch tables. pandapower has it for three-phase and line-to-line currents at the bus | low: the recalled formulas have `U_rG`, and pandapower has it too. The quoted values at HG1 and HG2 are pandapower's own and add nothing | `U_rG / Un - 1`: 5 % at both generator buses of the test network |
| 4 | `c_max` in `K_S`, `K_SO`, `K_G,S`, `K_G,SO` is that of the generator's bus, as in pandapower | low; it matters only for a generator at low voltage with a unit transformer | 4.8 % of the factor with a tolerance of 6 % (1.05 for 1.1). Tested with a unit at 0.69 kV, by hand and against pandapower; none of the other networks here has a generator at or below 1 kV |
| 5 | `K_S` does not read `p_G`. Recalled: where the generator's voltage is permanently above `U_rG`, `U_rG (1 + p_G)` takes the place of `U_rG` in `K_S`. pandapower does not read it either | medium | with `p_G` = 5 % in the example: `K_S` 9.3 % smaller, the current at the transformer's high-voltage bus 2.4 % higher (11.36 against 11.09 kA) |
| 6 | A feeder, a motor or an asynchronous generator at the bus of a unit's generator has the impedance it has anywhere, and for a fault at that bus the voltage `c U_rG / sqrt(3)` drives it with everything else. pandapower as perunit. Its impedance is made for `c Un / sqrt(3)`: a feeder's `Z_Q = c Un² / S"k` so that it feeds `S"k / (sqrt(3) Un)` at its own bus | medium: whether the standard knows this arrangement at all was not found out. A generator there is treated otherwise (difference 8) | `U_rG / Un - 1` of that source's part: with a feeder of 500 MVA at the 20 kV bus of the example 64.66 kA against 63.94 kA with the feeder's own 14.43 kA, 1.1 % more; with a motor of 10 MW 51.68 against 51.58 kA, 0.2 %. Nothing where the bus has the generator's rated voltage |

Decided for this work and stated here because it was a choice: all kinds
of fault at a bus use the same network (difference 2 is where that
departs from pandapower); for the lowest currents the factors of a unit
keep `c_max`; a generator that is no unit at the bus of a unit's
generator has the voltage of the fault in its `K_G` (difference 8),
which no recalled formula covers.

## What the networks cost

A network without units is compiled and factorized once, as before. With
units, a calculation compiles the network for faults outside once (it is
what says which networks are needed), and compiles and factorizes one
more network for every bus of a unit's generator among the faulted
buses, each solved for that one bus. A fault at buses outside costs
nothing more than before.

Measured through `perunit.calc_sc` on one machine whose timings vary by
tens of percent between runs, minimum of several runs, a meshed chain of
110 kV buses with units along it, faults at all buses, against the same
network with the units as plain generators and network transformers.
Measured again on 2026-12-23, after the corrections of the review, which
add one pass over the branches to every compilation of a network with
units:

| Buses | Units | With units | As plain elements | More |
|---:|---:|---:|---:|---:|
| 200 | 1 | 8.3 ms | 7.5 ms | 0.8 ms |
| 200 | 5 | 10.5 ms | 7.8 ms | 0.5 ms a unit |
| 200 | 20 | 17.6 ms | 8.1 ms | 0.5 ms a unit |
| 2000 | 1 | 240 ms | 232 ms | 9 ms |
| 2000 | 5 | 269 ms | 238 ms | 6 ms a unit |
| 2000 | 20 | 348 ms | 239 ms | 5 ms a unit |

The complete test network (13 buses, two units): 5.6 ms against 5.1 ms.
The day before, the same script gave 1.0, 0.5, 0.5, 8, 4 and 5 ms in the
last column: the two measurements differ by what the machine does.
Not a benchmark: an order of magnitude. A network with many units, all
of whose generator buses are faulted, pays for each; the ADR names what
would avoid it. Not measured again after the closing of 2026-12-23,
which makes the check of that pass look at the equivalent frequency too:
for the transformer of every unit, its two-port at that frequency is
made once more than before. A network without units has no such pass.

## Review

Two reviewers on 2026-12-22 and 23, independent of the author and of
each other, with the code and the means to run it against pandapower,
and without the text of the standard. The first was told to find wrong
numbers and wrote a reference of its own: in ohm, the fault solved in
symmetrical components from node equations, one network per fault
location, derived neither from this code nor from pandapower's. The
second read the code and the documents against each other and changed
the code to see which tests notice. Their scripts are not in the
repository.

Confirmed by the first reviewer, on the code as it was before the
corrections below (what holds of it afterwards is under
[Verification](#verification)):

- **Against its reference**, 600 random networks with units from a
  generator of networks of its own, four kinds of fault, both cases:
  three-phase and line-to-line currents, impedances, powers, peak
  currents by three methods and thermal currents within 1.1e-13;
  line-to-earth and line-to-line-to-earth currents within 2.7e-9, at the
  generators' buses of units with rows of `net.earthing` too; the branch
  tables of a fault at a generator's bus within 1.3e-8, but for 2.4e-7
  on a line-to-earth current of 1e-13 kA.
  *(Added 2026-12-23: the thermal currents of that comparison are those
  of the code of that time. Under method B and above a peak factor of
  1.99 perunit's are others now: M2S report, differences 14 and 15.)*
- **Against pandapower** on the 300 of them that pandapower can
  calculate: three-phase and line-to-line, within 8.6e-14; line-to-earth
  away from the generators' buses of units below 1e-6 with pandapower's
  impedance at generators given to perunit, but for islands of the zero
  sequence without a path to earth, which is older than this work
  ([S report](S.md)).
- **The benchmark**, typed again from the upstream data: every number of
  the tables above, and their counts.
- **The numbers of this report outside the tables**: the factors, the
  sizes of differences 1 to 7 and of rows 1, 2 and 5 of "Open against
  the standard".
- **The regression oracle**: 2310 calculations, none differs.

Confirmed by the second reviewer: the four factors, the hand
calculations and the tables recomputed; no panic from malformed data;
the layer boundaries; the numeric contract and the solve layer
untouched; 48 changes of the code, one at a time, of which five made no
test of either suite fail and four more no Rust test (below).

Found, and fixed:

1. **A generator that is no unit at the bus of a unit's generator** had
   a current at that bus that depended on the nominal voltage the bus
   was given: 54.373 kA at 20 kV, 54.142 kA at 21 kV, 0.43 %. Found by
   both. **This changes results**: in the network of a fault at that
   bus, such a generator's `K_G` has the rated voltage of the unit's
   generator in place of the nominal voltage of the bus. Nothing changes
   where the two voltages are equal, at any other bus, or in a network
   without such a generator. Difference 8; by hand in both suites.
2. **A unit transformer with an earthed star at its low-voltage side**
   differed from pandapower in line-to-earth faults, and the report said
   "equal". The second reviewer found YNyn with rated voltages off the
   nominal ones; followed up, Dyn and Yyn differ the same way, and an
   impedance at the neutral of such a star far more. perunit's values
   are those of a hand calculation; the code did not change. Difference
   9, with tests; the summary now says which vector groups were
   compared, and Dy, ZNd and ZNyn, which no test had, are compared.
3. **Where the quoted values come from** was said beyond what the file
   says: "values of a third program, independent of pandapower's code".
   The section above replaces it, and the same sentences in the test
   file, the README files, the roadmap and the notes in the M2S and S
   reports.
4. **`c_max` of the generator's bus** in the factors was held by no
   test: with that of the high-voltage bus every test passed. Now a unit
   at 0.69 kV, by hand and against pandapower.
5. **Guards that no test held**: the branch tables of a fault that is
   not this network's; the refusal of `vkr_percent` above `vk_percent`
   of a unit transformer; the check that the factors are numbers above
   zero; `ResultTable::fill_from` for a row that holds values in both
   tables. Each has a test now.
6. **The Rust tests alone** did not hold two units at different
   generator buses, nor the factor of the fictitious resistance for the
   peak current. Both by hand in `tests/power_station_units.rs` now.
7. **NaN in `trafo.oltc`** was an undeclared difference. Difference 10.
8. **`gen.xdss_pu = 1e300` on a unit** was refused by the solver,
   without element or column. Now by the compile layer:
   `gen[0].power_station_trafo names a transformer that has no usable
   impedance with the correction factor of the power station unit`. The
   column is the one that makes the unit; `xdss_pu` is one of several
   that can cause it (`pg_percent`, the rated voltages). The verifier
   found this fixed in part; what was left was done on 2026-12-23
   ([Verification](#verification), 2).
9. **pandapower's impedance at generators** was written as "an
   admittance of 1 / (1000 + 1000j) ohm", which is neither its unit nor
   its size. Corrected here, in the comments of the tests, and with
   dated notes in the S report and the roadmap.
10. **Row 2 of "Open against the standard"** did not name the nominal
    voltage of the auxiliary bus; row 4 said no network exercised it.
11. **"The columns are read for a fault only"** was not exact: see
    "What it does not do".
12. **The factor on the zero-sequence impedance of a unit's generator**
    was held by a test in which it moved the result by 1.5e-10. A test
    with 2 ohm at the neutral, where it is worth 7e-4, in both suites.
13. **Three intermediate numbers in the comments of two hand
    calculations** were wrong; the asserted values were right.
14. **Lists that upstream quotes and this report did not mention**: in
    the table of what is not here.
15. **Changes of the interface** beyond `ShortCircuitOptions.variant`:
    under "For the project lead".
16. **What M2S declares at a generator's bus shows at that of a unit**:
    said above, with a test.

After these, 16 changes of the compile layer, one at a time, each make
a Rust test fail: the five that no test had noticed (one of them in two
places), the three that the Python tests alone had noticed, and seven
more: at the places the corrections touched, at the voltage of the
generator's bus, at the zero sequence of the unit transformer and at the
rows a network serves. Three of the 16, tried against the
Python tests with a module built for it, make a Python test fail too.

Not changed: the fourth change that the Rust tests alone do not notice,
a boundary between the classes of the fictitious resistance, is in code
of before this work ([M2S](M2S.md)); the Python tests hold it. What
needs the text of the standard is in the section above.

### Verification

On 2026-12-23 a verifier checked the corrections: independent of the
author, of the two reviewers and of whoever made the corrections, with
the tree and the installed wheel, changing neither.

What it ran again:

- both suites: 193 Rust tests on a fresh build, 734 passed and 136
  skipped in Python;
- the regression oracle: 2310 calculations, none differs;
- **the first reviewer's suite on its 600 networks**, 442 334
  comparisons against the reviewer's reference and against pandapower:
  the same counts key by key, and no worst value above the reviewer's
  beyond rounding. The reviewer had run it before the corrections.
  Correction 1 (difference 8) departs from the reviewer's reference by
  design: at the bus of a unit's generator where a generator that names
  no transformer sits and the unit generator's rated voltage is not the
  nominal voltage of the bus, which is 76 of the 1036 generator buses of
  units in those networks, in 71 of them. With the reference as the
  reviewer left it the final code differs there, by up to about 1 % of
  the current. So the verifier put that one rule into the reference for
  the set of 300 networks in which all such buses are (it applies 468
  times; 210 891 comparisons) and left the reference untouched for the
  300 that pandapower can calculate (231 443 comparisons). The rule put
  into the reference is the rule the code has: for difference 8 itself
  this run is no evidence, and the hand calculations remain the only
  one ("checked by hand only", below);
- the reviewers' smaller scripts, with the 138 values of the tables of
  this report found as written and the sizes of the differences
  recomputed;
- before against after the corrections, value by value: 220 networks
  with units, 7976 calls; all 784 rows of `res_bus_sc` that changed are
  at the 33 buses that correction 1 names, every such bus changed, and
  nothing else did;
- the 16 changes of the code named above, each of which makes a Rust
  test fail, and four of its own.

Its verdicts on the 17 findings of the two reviews: 16 fixed, and
finding 8 above (`xdss_pu = 1e300`) fixed in part. Its own six findings,
and what was done about each on the same day, by another hand than the
verifier's; a second verifier checked it afterwards (below):

1. **The agreement with the reviewer's reference was written as present
   evidence** in ADR-0011, and this section did not say that the run was
   not repeated after correction 1. Said above and in the ADR.
2. **What finding 8 had left.** The check looked at the transformer's
   admittance; the matrix for method C is made of its reciprocal, so
   values a little less absurd (`xdss_pu` from 1e154 to 1e161,
   `pg_percent = 1e160` without a tap changer, a rated voltage of 1e80
   or 1e78 kV with one) passed it and ended in the solver's refusal,
   and the documents knew two outcomes where there were three. Now the
   transformer of a unit is checked as the sources are, at the power
   frequency and at the equivalent frequency, by what both matrices are
   made of; the zero sequence names the unit too; and a transformer
   that the factor leaves no impedance at all is said of the unit. No
   range of plausible factors was introduced. Tests in both suites,
   among them the verifier's four cases. **Then everything in between
   was measured, and the measurement found more than was looked for**:
   numbers that are not those of the formulas, some of them not finite,
   from about ten orders of magnitude of absurdity, and the solver's
   refusal of a matrix that rounding made singular. That is described
   under [Absurd values of a unit](#absurd-values-of-a-unit), is older
   than this work and not of the units, and is **not fixed**: see "For
   the project lead".
3. **No test had two units for a refusal**, so naming the wrong
   generator passed both suites. Now every refusal of a unit is tested
   once for either of two units whose labels are not their positions,
   in both suites, and the refusal of text in `oltc` or `pt_percent`
   once in the third of four transformers labelled 4, 8, 6 and 2. No
   refusal turned out to name the wrong element or a position.
4. **The Rust tests alone did not hold two properties of correction 1**:
   that the changed `K_G` applies at the unit's bus only, and that the
   fictitious resistance of that generator carries it. Two hand
   calculations in `tests/power_station_units.rs`.
5. **`perunit.schema()` does not exist.** Corrected below; ADR-0010 has
   the same name, and a dated note there says so.
6. **Leftovers**: the sentence of ADR-0010 on pandapower's admittance at
   generators (the same dated note); the `# Errors` section of
   `compile_short_circuit`, which lists every refusal of a unit now;
   "rounded" where the table says 66 rounded and 2 cut off; one date
   for the review in the roadmap and here.

After that, the three changes of the code that the verifier had found
no Rust test for (the two of finding 4 and the wrong generator of
finding 3) each make a Rust test fail, the last a Python test too. So
do ten more changes at the new check, one at a time: the check at the
power frequency only; the position of the generator for its label; the
transformer of the first unit alone checked; the first unit named in
the zero sequence; the transformer named in place of the unit, where
the factor leaves it no impedance at all and in the zero sequence; the
unit named in place of a transformer that has no impedance of its own;
the message of the other network; a bound of 1e-100 p.u. that is not
there; no check at all. Four of the ten, tried against the Python tests
with a module built for it, make a Python test fail too.

**A second verifier**, on the same day and independent of all the
others, checked that closing, again with the tree and the installed
wheel and changing neither. What it ran: 196 Rust tests on a fresh
build and 735 passed, 136 skipped in Python; the regression oracle, of
whose 2310 calculations none differs; a module built from the tree
against the installed wheel on 260 networks with units, 9 424 calls,
the same in every table; the code before the closing against the code
after it on those calls, where no value and no outcome differs, and on
a scan of absurd values of its own, 48 664 calls, where the 27 666
that are calculated in both have the same numbers and the 1 204 that
changed all became refusals by name; the first reviewer's suite on its
600 networks once more (442 334 comparisons, the same counts and worst
values); and 25 changes of the code of its own, besides the three
named above.

Its verdicts: findings 1, 3, 4, 5 and 6 fixed, and the check of
finding 2 in, right and tested. What the measurement of finding 2
found it confirmed with an exact reference of its own (2 184 of its
48 664 calls with a cell that is not the formulas', 68 with an
infinite peak current, 32 refused by the solver) and left as it is:
open, and a decision, not a repair ("For the project lead"). Four
small findings of its own, done after it and seen by no third party:
a negative `vk_percent` is calculated where this report said a value
below zero is refused; a comment in the Rust test gave the edge of
another unit; what "within 1e-6" is measured against was not said;
and of its 25 changes five made no test of either suite fail, of which
one changes nothing, three remove conditions of the new check that
cannot decide alone, and one removes a condition that no test held:
that every admittance of the transformer's two-port is finite. A case
in both suites holds it now (`trafo.vn_hv_kv = 1e-152` without a tap
changer, a fault at the generator's bus), and the change that removes
the condition makes the Rust test fail.

## Tests

With this work `cargo xtask check` runs 196 Rust tests (176 before it)
and `cargo xtask python` ends with 735 passed, 136 skipped (620 passed
before it).

- `tests/power_station_units.rs`: 18 tests, the hand calculations above
  and the refusals.
- `crates/perunit-compile/src/results.rs`: 2 unit tests of
  `ResultTable::fill_from`.
- `python/tests/test_power_station_units.py`: 103 tests (with their
  parameters): the comparisons with pandapower, the ten differences,
  the refusals.
- `python/tests/test_iec60909_4.py`: 13 tests, 12 of them new: the
  tables above.
- `python/tests/test_calc_sc.py`: the two lines that expected a network
  with a unit to be refused now expect the refusals that are left (a
  transformer that is not marked, one that does not exist).
- Unchanged and passing: every test that was there. No result with a
  conformance test changed: 2310 calculations on the random networks of
  the test suite, none of which has a unit (three-phase and unbalanced,
  bus and branch tables), were compared bit for bit before and after
  this work, again after the corrections of the review and again after
  the closing of 2026-12-23, and do not differ; `cargo xtask reference`
  leaves `validation/reference` as it was.
- The closing of 2026-12-23 changed no number of a network with units
  either. 10 600 calls of `perunit.calc_sc` on 240 random networks with
  units (160 from the two generators of networks of the test suite, 80
  from the first reviewer's) were written down before and after it: the
  four kinds of fault, both cases, all buses with `ip` and `ith` by the
  three ways to the peak factor, and the branch tables of faults at up
  to two generator buses of units and at one other bus. The 9 116 calls
  that are calculated hold the same bytes in every table (27 556
  tables, 2.2 million values); the 1 484 that are refused (zero-sequence
  data that the networks of the three-phase generator lack, loops of
  phase shifts) are refused with the same words.

To run these alone (the Python tests need the wheel that
`cargo xtask python` builds and installs):

```bash
cargo test --test power_station_units
```

```bash
python -m pytest python/tests/test_power_station_units.py python/tests/test_iec60909_4.py
```

## For the project lead

- **ADR-0011** (a network per fault location) is proposed.
- **What changes for callers of the Rust crates**:
  - `ShortCircuitOptions` has a new public field, `variant`, and
    `Trafo` of `perunit-model` two, `oltc` and `pt_percent`: code that
    builds either struct by naming every field has to name them. The
    list of tables and columns that the Python reader takes from the
    kernel, `perunit._native.schema()` (a function of the private
    module; the package has no `perunit.schema()`), has the two columns
    more;
  - `ShortCircuit` has a new public field, `variant`;
  - `ShortCircuit::rows_of` and `SequenceNetworks::rows_of` no longer
    give the rows of the buses of units' generators in the network for
    faults outside, and the result tables write NaN there: a caller that
    compiles one network gets no values at those buses. A network
    without units is as before;
  - new: `Variant`, `UnitRatings`, `variant_of`, `variants_of`,
    `ResultTable::fill_from`.
- **A network that was calculated is refused** in one case: text, or a
  number among other values, in `trafo.oltc` or `trafo.pt_percent`, in a
  power flow too. The alternative is to read the two columns only where
  a unit is calculated.
- **Difference 7 is a refusal of what pandapower calculates.** Upstream's
  own `vde_232` is typed that way. The alternative is to read
  `power_station_trafo` as the mark.
- **Difference 6, two units at one bus and difference 8** go beyond
  pandapower; each is checked by hand only. For difference 8 the
  alternative is to refuse a generator that names no transformer at the
  bus of a unit's generator.
- **Difference 10**: the alternative is to refuse NaN in `oltc` of a
  marked transformer by name.
- **Numbers that are not right, from absurd values**
  ([Absurd values of a unit](#absurd-values-of-a-unit)). A unit with a
  value that is off by ten orders of magnitude or more, and short of the
  refusal by name, gets numbers that the formulas do not give, a peak
  current that is not finite, or the solver's refusal. The causes are
  in the solve layer and in the result tables of before this work, and
  an ordinary element with such a value does the same; pandapower too.
  It is open, and a decision:
  - leave it, as it is for every other element, said here and in the
    docstring of `calc_sc`;
  - bound the factor of a unit from below and refuse by name under the
    bound: in the example a factor of 1.9e-6 costs 2.1e-9 of a result
    and one of 1.9e-10 costs 1.7e-5, while a large one costs nothing
    (4.4e14, of a generator rated 1e-6 kV, is confirmed to 1e-15). That
    closes what the factor makes of `xdss_pu`, `pg_percent` and the
    generator's rated voltage. It does not close what a transformer's
    own values do (`sn_mva`, its rated voltages), which a network
    transformer does as well, and which bound is plausible is a
    judgement: none was introduced;
  - guard every calculation, with or without units: refuse a result
    that is not finite, and estimate how many digits the solution of
    the admittance matrix has left. That is a pass more in every
    network and touches the solve layer or the numeric contract, so an
    ADR; the threshold of 1e-10 p.u. in the branch tables and the peak
    factor of an impedance with `R/X` far below zero belong to it.
- **Rows 1, 2, 5 and 6 of "Open against the standard"** need the text.
  If the text says what is recalled, rows 1 and 2 are a third kind of
  network (a fault in the auxiliaries), which the mechanism of the ADR
  would carry.
- **There is still no value from a third program or from the technical
  report.** The quoted values would be worth more with their source: the
  network data and the results of another program, or the tables of the
  report itself.
- **0.06337 kA at B6** is missed by 0.03 %, and the four peak currents of
  `3ph_2gen` by up to 0.05 %; neither is explained.
