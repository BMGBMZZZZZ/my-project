# M2S report: three-phase short-circuit currents

- Date: 2026-12-01
- Branch: `m2s-short-circuit`, from `main` after M2
- Decision behind it: [ADR-0008](../adr/0008-short-circuit-before-archiving.md)
- Standard: IEC 60909-0:2016, the equivalent voltage source at the fault
  location
- Compared against: `pandapower.shortcircuit.calc_sc`, pandapower 3.5.6

## Summary

- `perunit.calc_sc(net)` computes, for a three-phase fault at every bus or
  at given buses: the initial symmetrical current `I"k` and power `S"k`,
  the peak current `ip`, the thermal equivalent current `Ith`, and the
  impedance at the fault; for a fault at one bus also what flows in every
  line and transformer.
- **Equal to pandapower** on everything that was compared: 35 situations
  built for the purpose, each for the highest and the lowest currents; 300
  random networks for the currents at the buses; 400 random networks for
  the branches, of which pandapower itself failed on 62 and the other 338
  were equal. Differences are below 1e-8 relative, most below 1e-13. Since
  2026-12-29 the two read the lowest currents differently (differences 19 and
  20 below), and the networks are written for pandapower so that it follows
  the same reading (`python/tests/reading.py`). As they are drawn 107 of the
  300 differ, all of them in the lowest currents, by up to 15 % in `I"k` and
  17 % in `ip`.
- **Deliberate differences** from pandapower, listed below, each with a test.
- **Places where perunit did what pandapower does and the reviewer doubted
  that the standard says so**: what became of each is under
  [Open against the standard](#open-against-the-standard). None was checked
  against the text of the standard, which was not at hand.
- **One check that does not go through pandapower's code**: the meshed
  network of IEC TR 60909-4 without its generators, against values from
  PowerFactory. Agreement to the four decimals given.
- **Not done**: power station units, the breaking current. See
  [What it does not do](#what-it-does-not-do). Unbalanced faults
  ([S](S.md)), faults from the state a power flow found ([K4](K4.md)) and
  what each source feeds (difference 27) came later.
- An independent review was run on the code and found no wrong current
  at a bus; what it did find is under [Review](#review).

## What was built

| Layer | What | Where |
|---|---|---|
| Model | Columns for short circuit on external grids, generators, static generators, motors, lines, transformers | `perunit-model` |
| Compile | `compile_short_circuit`: the network as admittances for a fault. Lines and transformers go through the same generic models as for the power flow, with the parameters the standard prescribes. Sources become impedances to earth or sources of current. A second matrix holds the network at the equivalent frequency of method C | `perunit-compile/src/short_circuit.rs` |
| Numeric contract | `FaultProblem`: the admittance matrix, those at equivalent frequencies, the voltage factor and the fault impedance of every row, current sources; `FaultStudy`: what solving it gives | `perunit-numeric/src/fault.rs` |
| Solve | `solve_faults`: one factorization, one solve per fault; complex systems as real ones of twice the size, so every LU backend serves | `perunit-solve/src/fault.rs` |
| Results | `res_bus_sc`; for one fault `res_line_sc`, `res_trafo_sc`, `res_trafo3w_sc`, and since 2026-12-30 `res_ext_grid_sc`, `res_gen_sc`, `res_motor_sc`, `res_sgen_sc` | `perunit-compile/src/short_circuit.rs` |
| Python | `perunit.calc_sc` | `python/perunit/_network.py` |

The layers hold: the solve layer sees matrices and rows and nothing of
feeders or transformers; the compile layer does not depend on the solve
layer (what solving gives is part of the numeric contract,
[ADR-0005, amendment 7](../adr/0005-numeric-contract-v1.md)).

What the element models do for a fault:

| Element | For a fault |
|---|---|
| Network feeder | `Z_Q = c Un² / S"kQ`, split by `R/X`; `c`, `S"kQ` and `R/X` of the case asked for |
| Line | series impedance only; for the lowest currents the resistance at `endtemp_degree`, 0.004 per kelvin from 20 °C |
| Two-winding transformer | rated short-circuit impedance and ratio, no magnetising branch, no vector group, no tap position; times `K_T = 0.95 c_max / (1 + 0.6 x_T)` for the highest currents |
| Three-winding transformer | the same for each pair of windings, `c_max` that of the lower voltage of the pair |
| Synchronous generator | `K_G (R_G + jX"d)` with `K_G = Un / (U_rG (1 + p_G)) · c_max / (1 + x"d sin φ_rG)`, for the highest currents only (1 for the lowest); for the peak current by method C the fictitious resistance 0.05, 0.07 or 0.15 `X"d` |
| Asynchronous motor | `Z_M = U_rM² / (I_LR/I_rM · S_rM)`, for the highest currents only |
| Asynchronous generator, doubly-fed generator | an impedance, by `generator_type`, for the highest currents only |
| Full-size converter | a source of the current `k` times its rated current, for the highest currents only |
| Impedance | its series impedances; where it stands for a transformer its ratio too (difference 22), and of its angle what the network around it does not turn by as well (difference 26) |
| Switch with an impedance | as it is |
| Load, shunt, storage, ward | left out |

Reproduce:

```bash
cargo xtask check
```

```bash
cargo xtask python
```

## Where perunit differs from pandapower, on purpose

1. **Two generators at one bus each have their own `K_G`.** pandapower
   applies the factor of the last generator of a bus to all of them. In the
   test network the current differs by 0.4 %.
2. **Method C scales the reactance of every source by itself.** At a bus
   with a generator pandapower's second matrix keeps the generator alone,
   with its fictitious resistance, and drops what else is connected there;
   at other buses it scales the sum of what is connected. The initial
   current is the same; the peak current differed by up to 20 % in a test
   with a generator at the bus of a feeder.
3. **Ward and extended ward equivalents are left out**, as loads and
   shunts are: the standard neglects passive shunt admittances in the
   positive-sequence system. pandapower adds their `pz_mw` and `qz_mvar`,
   the reactive part with the sign of a capacitor where the power flow has
   an inductor.
4. **The factor `m` of the thermal current uses the network's frequency.**
   pandapower's is that of 50 Hz whatever the network's is.
5. **An impedance element that differs by direction** has both of its
   reactances scaled in method C; pandapower scales one (0.02 + j0.1 and
   0.03 + j0.2 p.u. on 100 MVA behind 1000 MVA: 3.67 kA instead of 3.39
   in `ip`).
6. **Branch results are for one fault.** For faults at several buses
   pandapower writes per branch and per column the largest value over all
   faults; for the lowest currents the smallest `I"k` that flows in any of
   them, but still the largest `ip` and `Ith`. A row then mixes faults;
   perunit asks for one bus. Where no fault sends a current through a branch
   pandapower writes 1e10 kA for its lowest `ip` and `Ith`; perunit writes 0.
7. **The impedance of a transformer is that of its principal tap**, with
   two windings and with three, also where a characteristic table gives
   the short-circuit voltages for every tap position (changed on
   2026-12-29). pandapower takes the row of the table for `tap_pos`, with
   the ratio of the principal tap: that is neither the impedance `K_T` is
   made for nor the state the transformer is in, and the currents move
   with the tap position of the last power flow, by −11 to +15 % over a
   range of ±8 taps in two examples. `tap_pos` and the table are not read
   for a fault at all.

Found by the review and added to this list:

8. **Low voltage is up to and including 1 kV**, as in table 1 of the
   standard; pandapower takes a bus of exactly 1 kV for high voltage.
9. **An asynchronous or doubly-fed static generator adds to what else
   feeds its bus.** pandapower replaces what was there: with such a
   machine at the bus of a feeder the feeder is gone, 1.4 kA where there
   are 27.7.
10. **Method C scales the reactance of a source without resistance too.**
    pandapower scales only where there is a conductance; with a feeder of
    `R/X = 0` its peak current is 11 % higher than the radial factor
    gives for a chain, where both have to agree.
11. **A machine with `generator_type` "async" or "async_doubly_fed" feeds
    through its impedance only.** pandapower counts it a second time as a
    source of current while `current_source` is True, which is the
    default of `create_sgen`.
12. **`current_angle_degree` that is NaN** means the default angle for
    that converter; pandapower then returns NaN for every bus. Difference
    1 also holds for generators at buses joined by a switch (10 and 5 MVA
    beside 300 MVA at 10 kV: 22.67 kA instead of 22.87).

Found by the audit of 2026-12-29 and added to this list:

13. **What several converters add is the sum of the magnitudes** of what
    each adds by itself, `sum |Z_kj| I_j / |Z_kk|`: IEC 60909-0 writes the
    sum with the absolute values of the impedances. pandapower adds the
    converters among themselves as phasors, and the result to that of the
    voltage source by magnitude. The two agree for one converter, and for
    several at one bus with one angle. The branch tables hold phasors in
    both programs, so `current_angle_degree` changes those and no longer
    `res_bus_sc`.
14. **Method C scales the reactance of the fault itself**
    (`x_fault_ohm`), like every other reactance; pandapower leaves it at
    the frequency of the network. In one path from a source method C has to
    give the ratio `R/X` of that path, and now does with a fault impedance
    too (0.4 kV, 8 MVA, 0.02 ohm at the fault: 1.638 against 1.770).
15. **`m` follows its formula up to `kappa = 2`**, where it is 2: without
    resistance the d.c. component does not decay and `Ith = sqrt(3) I"k`.
    pandapower sets `m = 0` above 1.99, which makes `Ith` up to 42 % too
    low where `R/X` at the fault is below 0.0034.
16. **`Ith` by method B has the `kappa` of method C.** The factor 1.15 of
    method B is a margin on the peak; read as a time constant and limited
    to 2.0 it would say that the d.c. component never decays. This is a
    reading, not a quotation: the text of clause 12 was not at hand.
    Against the integral of the current in the network of IEC TR 60909-4
    and in random meshed networks it is within a few per cent; with the
    `kappa` of method B it would be up to 70 % too high.
17. **The peak factor `kappa_WD` of a doubly-fed generator is in its
    impedance and nowhere else.** pandapower takes it for the whole
    current of a fault at the bus of the unit, so that a unit of 2.5 MVA
    lowers the peak current of a 35 kV, 1000 MVA feeder from 43.5 to
    28.2 kA, and of two units at one bus the last one decides.
18. **The limit of method B at low voltage, 1.8, holds at 1 kV too**, as
    the voltage factor does (difference 8).
19. **`K_G = 1` for the lowest currents.** pandapower applies the factor,
    with `c_max`, there as well. With the usual data it is below 1, so its
    lowest currents near a generator are too high, by 5.8 % for a 10.5 kV
    set of `x"d = 0.18` at a 10 kV bus: not the safe side for protection
    that has to pick up. PowerFactory leaves the factor out for the
    minimum (its exports in the study, `docs/study`); a secondary source
    quotes 6.6.1 of the standard to that effect.
20. **Asynchronous and doubly-fed generators count for the highest currents
    only**, as motors and converters do. pandapower keeps their impedance
    in the lowest currents: twenty doubly-fed units of 2.5 MVA raise the
    lowest current of a 35 kV busbar by a quarter, asynchronous generators
    more than double it. For wind power stations a secondary source quotes
    7.1.2 of the standard to that effect; for asynchronous generators
    elsewhere it follows from what holds for motors.

21. **`K_T` of a pair of windings of a three-winding transformer has the
    `c_max` of the lower voltage of the pair**, as for two windings;
    pandapower has 1.1 for all three pairs. It matters with
    `lv_tol_percent=6` and a winding up to 1 kV: 41.79 against 40.03 kA for
    a 10/0.4/0.4 kV transformer, and 41.79 is what both programs give for
    the same pair as a two-winding transformer.
22. **What an impedance element has to earth is left out**, like the
    charging of a line: a 110 kV cable of 40 km behind 500 MVA gives the
    same current as a line and as an impedance (with the charging it was
    6.7 % less). The legs of a pi section that stands for a transformer are
    not to earth but its ratio, and that stays, as does its angle; the
    MATPOWER reader writes such elements. They are told apart by the
    admittances: for a ratio `t` at the from-side `Ytt / Yff` is `t²`, real
    and positive, and the transfer admittances of the two directions have
    one magnitude (until 2026-12-29 by the signs of the legs: a cable with a
    reactor at one end kept its charging, up to 8.8 % in `I"k`). **One case
    stays ambiguous**: without resistance and angle any two legs fulfil this.
    Two inductive or two capacitive ones are then taken for a line's, an
    inductive and a capacitive one for a ratio. A transformer with so much
    charging that it hides the ratio is taken for a line: at 110 kV behind
    500 MVA, with a ratio of 0.98, 0.1 p.u. of reactance and 0.41 p.u. of
    charging on 100 MVA, 1.8175 kA where 1.7563 flow. `calc_sc` warns of such an
    element. Method C scales the reactance of such a transformer as a whole;
    pandapower scales the middle of the pi section and leaves its legs (0.3 %
    in `ip` at a ratio of 0.95 in the test network).

23. **Voltages and powers in `branch_results` are written also where a
    transformer is off its nominal ratio**; pandapower leaves them NaN in
    the whole network then, and a unit of 35/10.5 kV on a 10 kV bus is
    enough. Before the fault the faulted bus has its voltage factor, and
    the others what the ratios on the way make of it, without load. They
    are NaN where these ratios do not multiply to one around a loop, and
    in another part of the network whose ratios are not nominal.

Found by the review of these changes, on the same day:

24. **A fault draws nothing in a part of the network that no branch joins to
    it.** With `branch_results` pandapower writes `k In` of the converters
    there, 0.17 kA behind one of 5 MVA at 20 kV in a network that knows
    nothing of the fault.
25. **`K_T` has the `c_max` of the lower of the two nominal voltages**,
    whichever side of the transformer is entered as `lv_bus`; pandapower
    takes that of `lv_bus`. It matters with `lv_tol_percent=6` for a
    transformer that steps up from 1 kV or less.
26. **The angle of an impedance element counts like the vector group of a
    transformer.** A fault leaves vector groups out: around a loop they add
    up to nothing, and what they make of the currents of the three lines is
    applied to the results. pandapower leaves out those of transformers and
    keeps the angle of an impedance element that stands for one, which is
    what its MATPOWER reader makes of a phase shift. Beside a transformer
    that turns as much the element is then the only one to turn: with two
    ways of 0.002 + j0.08 p.u. (100 MVA) in parallel, a transformer and an
    element, behind 500 MVA at 110 kV, both of 30 degrees, 2.919 kA, both of 150
    degrees 12.385 kA, where 2.188 kA flow whatever the angle. perunit did
    the same, and refused an unbalanced fault for phase shifts that do not
    add up. Now the angle is taken out as far as the network around the
    element turns by it too. What is left is that of a phase shifter in a
    loop, which is there for the fault as well (beside a transformer of 0
    degrees one of 30: 2.919 kA, by hand and in both programs). In the branch
    tables of a three-phase fault voltages and currents behind such an
    element are not turned by its angle, as they are not behind a transformer.

Since 2026-12-30:

27. **What every source feeds in is written** with `branch_results`:
    `res_ext_grid_sc`, `res_gen_sc`, `res_motor_sc` and `res_sgen_sc` hold
    `ikss_ka` and `ikss_degree` of every row, and `ip_ka`, `ith_ka` if asked
    for, by the factors of the fault as in the branches. pandapower creates
    the tables of external grids, generators and static generators without a
    column, and none for motors. The currents are phasors at the bus of the
    source: with those of the branches they add to nothing at every bus, and
    at the faulted one to `I"k`. Where converters feed the fault their sum
    stays below the `I"k` of `res_bus_sc`, which counts the share of every
    converter by its magnitude (difference 13). A source that the
    calculation leaves out holds NaN, not zero.

Refused by name where pandapower computes something or fails obscurely: a
DC line in service (pandapower stops with an internal error); a
`generator_type` it does not know; data that is missing for a source in
service; and since 2026-12-29, in a power flow too, a line of negative
length, a line between buses whose nominal voltages differ by more than
10 % (a 2 km line from a 10 kV to a 0.4 kV bus gave 222 kA), and an open
switch of a three-winding transformer at a bus that several of its windings
share, unless all of them are open ([M2](M2.md#behaviour-of-pandapower-found-in-m2),
difference 29).

## What it says beside the numbers

Since 2026-12-29 `calc_sc` raises a `UserWarning` for what its tables do
not show, limited to the parts of the network with the buses asked for
(`perunit_compile::Caveat`). pandapower is silent in all of these cases.
No number changes.

| Said when | Why it matters |
|---|---|
| Highest currents, and a storage, an extended ward or a static generator that is neither a source of current nor asynchronous is in service | they feed a fault and are left out: a battery of 22 MVA with `k = 1.2` is 1.45 kA at 10.5 kV |
| Only converters or motors supply a part of the network | the method has no source of voltage there; the results are NaN and not zero |
| Highest currents, and a transformer is the only way from a generator at its low-voltage side to the other sources, with no other source on this side and no consumption above a tenth of the generator's rating, transformers for own needs and what is behind them included | a power station unit in all but name. `K_G` and `K_T` apply and not `K_S`, `K_SO`. What the unit feeds is then, for usual data of a 100 MVA unit at 110 kV, 17 % lower to 14 % higher than with `K_S` and 11 % lower to 7 % higher than with `K_SO`; for a diesel set behind 0.4/10.5 kV 1 to 8 % lower (the factors as others quote them) |
| `topology="radial"` gives a peak factor more than 1 % below that of method C | `R/X` at the fault holds for one path from one source. With a grid of 300 MVA at 10 kV and a generator of 10 MVA behind 5 km of cable `ip` is 4 % too low at the bus of the grid and 22 % at that of the generator |
| The impedance at a bus has a negative resistance or reactance | there is no peak factor; what is asked for of `ip` and `Ith` is NaN where it needs one, and named; `I"k` stays |
| `parallel` above 1 with `rn_ohm` or `xn_ohm`, line-to-earth faults | one impedance for all neutrals, as in pandapower |
| Converters raise the current of an unbalanced fault by more than 5 % although the positive-sequence voltage, with what they feed in, is no lower than before the fault (a neutral earthed through a resistor or a coil, or isolated; converters that are strong against the network) | they are counted with `k In`, which they feed when the voltage falls: 0.40 kA become 1.22 kA behind 50.5 ohm at 35 kV in the study's off-grid mode ([S](S.md#limits-of-the-method-whatever-the-implementation)) |
| Transformers in a loop whose vector groups do not add up, three-phase faults | the fault leaves them out and is calculated as if they did; in operation they drive a current around the loop. An unbalanced fault is refused |
| An impedance element without resistance that can be a line or a transformer off its nominal ratio; also in a DC power flow | it is taken for a line (difference 22) |
| The rated voltages of a transformer fit its buses better with two of them exchanged; also in a power flow | it is calculated as it stands, connected the wrong way round |
| A line or a switch joins two nominal voltages less than 10 % apart; also in a power flow | voltages in per unit pass unchanged, as through a transformer |

## What it does not do

- **Unbalanced faults** (line-to-earth, line-to-line, with earth) were not
  part of M2S. They exist since 2026-12-18: [report S](S.md).
- **Power station units** (`K_S`, `K_SO`): refused.
- **The superposition method** with the voltages of a power flow
  (`use_pre_fault_voltage`) is not an option of `calc_sc`; since 2026-12-29
  `perunit.calc_fault` is that method ([K4](K4.md)).
- **The breaking current `Ib` and the steady-state current `Ik`**, which
  pandapower does not compute either. `ip` and `Ith` are those of a fault
  far from generators: near a generator the decay of its contribution is
  not modelled, and `Ith` is then too high rather than too low. Nor is there
  a word about how long the d.c. component keeps the current from passing
  through zero, which is what a breaker beside a generator has to stand.
- **Method B with `topology="auto"`**, which needs a search of all paths
  from a bus to the sources.
- **`res_switch_sc`**: the current through a closed switch between buses is
  not written.

## Limits of the method, whatever the implementation

- **Converters.** IEC 60909-0:2016 gives a full-size converter as a source
  of a current of given size, `k` times the rated current, to be had from
  the manufacturer. It does not model fault ride-through control or the
  current limiting of a specific converter, and a grid-forming converter
  does not fit the model. In a network dominated by converters (a data
  centre with storage and PV, a microgrid in island operation) the result
  is what the standard prescribes and may be far from what flows. In
  island operation without a feeder or a synchronous machine there is no
  impedance source at all and the method has nothing to compute.
- **Lowest currents.** Converters are left out of them, as in pandapower.
  For protection that has to pick up on the lowest fault current in a
  network fed mainly by converters, this is the case that matters and the
  one the method says least about.
- **Currents of current sources add by magnitude** to that of the voltage
  source and to one another: an upper bound, not a phasor sum.

## Evidence

| What | Compared with | Result |
|---|---|---|
| Feeder, lines, two transformers; highest and lowest; `ip` by three methods; `Ith`; fault impedance; 6 % tolerance | pandapower | equal, 2e-14 |
| 35 situations of sources, branches, switches, islands | pandapower | equal |
| 300 random networks, `res_bus_sc` | pandapower | no difference (since 2026-12-29: with the networks written for the same reading of the lowest currents, see the summary) |
| 400 random networks, branch tables for one fault | pandapower | 338 equal, 62 on which pandapower fails |
| 132 random networks in which transformers are written as impedance elements, in either direction, some beside another transformer (2026-12-29) | the same networks with transformers, every column of a three-phase and a line-to-line fault | equal, 2e-12 |
| 105 random networks with impedance elements of any angle in loops with transformers (2026-12-29) | `calc_fault` of the network without load, which has every angle in its matrices | equal, 1e-14 |
| Network of IEC TR 60909-4 without generators, `I"k` and `ip` by method C at five buses | values from PowerFactory, as given in pandapower's test file | largest difference 9e-5 kA in 40 kA |
| The feeder alone | its own short-circuit power | exact |
| A fault's branch currents | sum to the fault current; voltage zero at the fault | to 1e-9 |
| Currents of the sources (2026-12-30) | hand calculation of five kinds of sources at two buses; Kirchhoff's law at the buses of 118 random networks for three-phase faults (without those of three-winding transformers, whose currents have no angles in that table), and for every line and sequence at the buses of 109 for unbalanced ones | 1e-11 relative; 1.3e-13 kA |

Tests: `python/tests/test_calc_sc.py` and `test_iec60909_4.py`, 60 of the
random networks for buses and 60 for branches among them; since 2026-12-29
`test_sc_standard.py` for what the standard has and pandapower has not, by
hand calculation, and since 2026-12-30 `test_sc_sources.py` for what the
sources feed in; unit tests of the solver and of the standard's factors in
the crates.

The check against PowerFactory's values is in the test suite since the
project lead decided on the port: `python/tests/test_iec60909_4.py`, with
the network taken from pandapower's `test_iec60909_4.py` (BSD-3-Clause,
licence beside the test) at the commit and file hash that the lead's
collection of cases (`BMGBMZZZZZ/cases`, `public/iec60909`) pins. That
collection holds no network data of its own for IEC 60909: it runs
pandapower's tests on the full network, with power station units, which
perunit does not model, and with a line-to-line fault, which it did not model
then. Of the upstream tests only the one without generators was run here.

What this evidence did not cover: a hand calculation from the standard
itself, and the factor `K_G` and asynchronous machines by anything but
pandapower. Since then `python/tests/test_iec60909_by_hand.py` calculates a
generator with `K_G` and a motor at one bus by hand, with method C, and
`test_sc_standard.py` asynchronous and doubly-fed generators, converters and
the factors of three-winding transformers.

## Open against the standard

The review of M2S named seven places where perunit did what pandapower does
and the standard was doubted to say so. Neither the author nor the reviewer
had the text of the standard at hand. The audit of 2026-12-29 did not have it
either; it looked for quotations (official previews, copies, other projects
that cite clauses) and at PowerFactory's results. What rests on a quotation
by others is marked **quoted**; someone with the standard open should still
check it.

| # | Doubt | State since 2026-12-29 |
|---|---|---|
| 1 | `K_T = 1` for the lowest currents (the default; `kt_at_min=True` applies it) | **Default confirmed, quoted**: in the edition of 2016 the correction factors are for the highest currents only (6.3.3, 7.1.2). PowerFactory's lowest currents have no `K_T` either. The option is the reading of the 2001 edition, whose conditions for the lowest currents do not mention the factors. `K_G` was applied there and is not any more (difference 19) |
| 2 | The fictitious resistance of a generator is used in method C only; the radial factor and method B take the real one | **Open.** The real resistance is mostly the smaller one, so `ip` comes out higher; `calc_sc` warns where the radial factor gives less than method C |
| 3 | Method C did not scale the fault's own reactance | **Corrected** (difference 14). The standard knows no fault impedance; the extension is consistent now |
| 4 | Converters were added as phasors among themselves | **Corrected, quoted**: formula (34) has the absolute values of the impedances throughout (difference 13) |
| 5 | Asynchronous and doubly-fed generators were kept for the lowest currents | **Corrected, quoted** for wind and photovoltaic power station units (7.1.2), by analogy for others (difference 20). No rule was found for storages |
| 6 | The peak factor of a doubly-fed generator replaced that of the whole current | **Corrected** (difference 17) |
| 7 | `K_T` of a three-winding transformer took `c_max = 1.1` for all pairs | **Corrected** (difference 21) by what holds for two windings; no quotation settles it for a pair with a low-voltage winding |

Also open: transformers that belong to a wind or photovoltaic power station
unit are said to take no `K_T` (6.8.1, a quotation by others); the model has
no column that says so, and every transformer takes the factor. How a storage
counts in the lowest currents: it is left out, like photovoltaics.

**Editions.** This is IEC 60909-0:2016. Catalogue entries say that edition
3.0 (IEC 60909-0:2026, published on 2026-07-23) has replaced it; what others
report of it is that doubly-fed units are treated differently (a factor
`K_PD`, no `kappa_WD`), that one of the three ways to the peak factor of
parallel sources is gone, and that power electronic converters have a clause
of their own. GB/T 15544.1-2023, in force since 2023-10-01, is a modified
adoption of the 2016 edition: among other things it is said to have other
voltage factors at extra-high voltage and not to let a converter plant of up
to 5 % of the bus's current be left out. None of this is in the code.

## Review

One reviewer with the code, the means to run it against pandapower, a
random generator of its own (not the repository's), and no account of the
code from its author.

**No wrong number in `res_bus_sc` was found** outside the stated
differences: 149 of the reviewer's 150 random networks equal pandapower,
which fails on the 150th. A network of a feeder, a generator and a motor at
one bus was calculated by hand by the reviewer, independent of pandapower:
`I"k`, `ip` by method C, `Ith` at 50 and 60 Hz and the minimum case agree
to 1e-14, and so does the reasoning for the differences 1 to 4.

Defects, fixed, each with a test:

| Finding | What was wrong |
|---|---|
| Branch tables of another fault | after a fault at a bus without voltage, `res_line_sc` still held the currents of the fault before; now NaN |
| Results after a failure | a call that failed left the tables of the call before; now they are empty |
| pandapower's tables removed | a call without branch results deleted `res_line_sc` and the like from the network; now they are empty frames, as pandapower leaves them |
| A side of a three-winding transformer that is out | 0 where pandapower has NaN; now NaN |
| `current_source` NaN | read as "not a source" while an absent column means "a source"; now an error that names it |
| Errors that named the wrong thing | a range of regulation of -100 %, extreme ratings and ratios surfaced as an internal error about the matrix or named another element; now they name element and column. A peak factor below 1 of a doubly-fed generator gave NaN; refused |
| Refused for data a fault does not read | a tap changer at the star point, an "Ideal" tap changer with both steps; tap changers are no longer read for a fault |
| `bus=True` | taken as bus 1; now a TypeError |

Changed later: an extended ward without impedance was refused though ward
equivalents take no part, and a switch at a three-winding transformer as in
the power flow; both are calculated since 2026-12-29. Not changed:
`solve_faults` does not check values that are finite and make no sense (a
negative voltage factor, a fault impedance that cancels the network's).

Differences from pandapower that this report did not list: 8 to 12 above.
All five are places where the reviewer judged perunit's result the right
one; the tests did not cover them because the random generator had been
written to avoid what was already known to differ, and with it what was
not known.

About the tests: the comparison helpers compare what they say; they pass
nothing that differs. Their tolerance is absolute below 1, so a resistance
of 0.003 ohm is held to 3e-7 relative. Networks on which pandapower fails
are skipped in the comparison of branches (9 of the 60 seeds).

## Decided by the project lead (2026-12-01)

1. **`K_T` for the lowest currents is an option**: `calc_sc(...,
   kt_at_min=True)` applies the correction factor in both cases; the
   default stays pandapower's, since the text of the standard was not
   checked. In the test network the option raises the lowest current at
   the 20 kV busbar by 2.2 % and lowers it at 0.4 kV by 0.8 %.
2. **The network of IEC TR 60909-4 is ported** from pandapower's tests.
3. **M2S is accepted**; the project is archived with it.

Left open then: rows 2 to 7 of "Open against the standard", and row 1's
default. See there for what became of them.
