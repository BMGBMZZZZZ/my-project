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
- **Not done**: the steady-state current. See
  [What it does not do](#what-it-does-not-do). Unbalanced faults
  ([S](S.md)), faults from the state a power flow found ([K4](K4.md)), what
  each source feeds (difference 27), the [breaking current](#breaking-current)
  and [power station units](#power-station-units) came later.
- An independent review was run on the code and found no wrong current
  at a bus; what it did find is under [Review](#review).

## What was built

| Layer | What | Where |
|---|---|---|
| Model | Columns for short circuit on external grids, generators, static generators, motors, lines, transformers | `perunit-model` |
| Compile | `compile_short_circuit`: the network as admittances for a fault. Lines and transformers go through the same generic models as for the power flow, with the parameters the standard prescribes. Sources become impedances to earth or sources of current. Further matrices hold the network at other frequencies: the equivalent one of method C, and those from which a d.c. component is solved for | `perunit-compile/src/short_circuit.rs` |
| Numeric contract | `FaultProblem`: the admittance matrix, those at other frequencies, the voltage factor and the fault impedance of every row, current sources; `FaultStudy`: what solving it gives | `perunit-numeric/src/fault.rs` |
| Solve | `solve_faults`: one factorization, one solve per fault; complex systems as real ones of twice the size, so every LU backend serves | `perunit-solve/src/fault.rs` |
| Breaking current (2026-12-30) | the factors `mu` and `q`, how the sources reach a fault, what is left when a breaker opens | `perunit-compile/src/breaking.rs`, `topology.rs`, `without_load.rs` |
| D.c. component (2026-12-30) | what is left of it after some time, for the fault and for the share of every source; its whole course, for the peak and the heat of a source | `perunit-compile/src/decay.rs`, `one_loop.rs`, `shares.rs` |
| Power station units (2026-12-30) | their factors, what belongs to one, a network of its own for the faults at its generator | `perunit-compile/src/units.rs` |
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
| Two-winding transformer | rated short-circuit impedance and ratio, no magnetising branch, no vector group, no tap position; times `K_T = 0.95 c_max / (1 + 0.6 x_T)` for the highest currents, or the factor of its [power station unit](#power-station-units) |
| Three-winding transformer | the same for each pair of windings, `c_max` that of the lower voltage of the pair |
| Synchronous generator | `K_G (R_G + jX"d)` with `K_G = Un / (U_rG (1 + p_G)) · c_max / (1 + x"d sin φ_rG)`, for the highest currents only (1 for the lowest), or the factor of its [power station unit](#power-station-units); for the peak current by method C the fictitious resistance 0.05, 0.07 or 0.15 `X"d` |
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
    reading, not a quotation: the text of clause 14 was not at hand.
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
    admittances: for a ratio `t` at the from-side `Ytt / Yff` is `t²`. An
    element is a transformer if this ratio and its angle leave less to earth
    than a plain impedance does; one without an angle only if its legs also
    have the conductances that the ratio gives them, which a line's do not.
    No values have to be equal for that, so that those of a table with few
    digits will do. (Until 2026-12-29 the signs of the legs decided: a cable
    with a reactor at one end kept its charging, up to 8.8 % in `I"k`. For a
    day the quotient had to be real to nine digits: a 110/20 kV transformer of
    25 MVA that turns by 150 degrees gave 7.053 instead of 6.142 kA behind
    3000 MVA if it was written with nine digits or as `float32`.) **One case
    stays ambiguous**: without resistance there are no such conductances.
    Two inductive or two capacitive legs are then taken for a line's, an
    inductive and a capacitive one for a ratio. A transformer with so much
    charging that it hides the ratio is taken for a line: at 110 kV behind
    500 MVA, with a ratio of 0.98, 0.1 p.u. of reactance and 0.41 p.u. of
    charging on 100 MVA, 1.8175 kA where 1.7563 flow. `calc_sc` warns of such an
    element, and of one whose conductances are only part of what its ratio
    needs. Method C scales the reactance of such a transformer as a whole;
    pandapower scales the middle of the pi section and leaves its legs (0.3 %
    in `ip` at a ratio of 0.95 in the test network).

23. **Voltages and powers in `branch_results` are written also where a
    transformer is off its nominal ratio**; pandapower leaves them NaN in
    the whole network then, and a unit of 35/10.5 kV on a 10 kV bus is
    enough. Before the fault the faulted bus has its voltage factor, and
    the others what the ratios on the way make of it, without load. They
    are NaN behind a loop around which these ratios do not multiply to one, and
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
    degrees one of 30: 2.919 kA, by hand and in both programs). In the tables
    of a three-phase fault, those of the sources too, voltages and currents
    behind such an element are not turned by its angle, as they are not behind a
    transformer.

Since 2026-12-30:

27. **What every source feeds in is written** with `branch_results`:
    `res_ext_grid_sc`, `res_gen_sc`, `res_motor_sc` and `res_sgen_sc` hold
    `ikss_ka` and `ikss_degree` of every row, and `ip_ka`, `ith_ka` if asked
    for, by [factors of its own](#the-current-of-a-single-source); those of
    lines and transformers stay by the factors of the fault, as in pandapower.
    pandapower creates the tables of external grids, generators and static
    generators without a column, and none for motors. The currents are phasors
    at the bus of the source: with those of the branches they add to nothing at
    every bus, and at the faulted one to `I"k`. For a three-phase fault their
    angles leave out the vector groups on the way, like those of the branches
    (difference 26): the current of a source on the other side of a Dyn5
    transformer has an angle of -76.45 degrees where 73.55 would be measured.
    For an unbalanced fault they are in. Where converters feed the fault their sum
    stays below the `I"k` of `res_bus_sc`, which counts the share of every
    converter by its magnitude (difference 13). A source that the
    calculation leaves out holds NaN, not zero.
28. **The breaking current** `ib_ka` and its d.c. component `idc_ka`, with
    `ib=True` and `tmin_s`: [below](#breaking-current). pandapower has
    neither, nor the column `pole_pairs` of `net.motor`, which is perunit's
    own.

[Power station units](#power-station-units), which both programs have (the
numbers are those of a unit of 100 MVA behind a 110 kV feeder of 5000 MVA,
`python/tests/test_sc_units.py`):

29. **The name in `gen.power_station_trafo` makes the unit, and a transformer
    of a unit has no `K_T`.** pandapower goes by the column
    `trafo.power_station_unit` for that: a transformer that is named and not
    marked has `K_T` and `K_SO` both, 91.85 instead of 90.74 kA at the generator.
30. **The lowest currents have no factor of a unit**, as they have no `K_G`
    (difference 19). pandapower applies them, 79.07 against 77.49 kA at the
    generator and 17.71 against 17.41 kA at 110 kV. The rated voltage of the
    generator stays the source at its busbar in both programs.
31. **A range of taps that is not given is none.** For an empty `pt_percent`
    pandapower takes the range of the tap changer in the other columns, and
    with the sign that lowers the current: 28.25 instead of 28.35 kA at 110 kV
    for two steps of 2.5 % on either side, where a `pt_percent` of 5 gives 28.46.
32. **`K_S` and `K_SO` have the `c_max` of the high-voltage side**, for which
    they are made; pandapower takes that of the generator's bus. It matters with
    `lv_tol_percent=6` and a generator up to 1 kV, whose current at 10 kV
    pandapower has too high by 1.1/1.05.
33. **A fault with earth at the generator is one inside the unit too**, with the
    impedances and the rated voltage for it. pandapower takes those for faults
    elsewhere at every bus of a line-to-earth fault. Its generators have no
    neutral to earth, so that it shows in `rk_ohm`, `xk_ohm` only.
34. **A unit is what the network makes of it**: every bus at the voltage of the
    generator, behind a cable, a reactor or a closed breaker too, is inside, and a
    generator that is parted from its transformer is one on its own.
    pandapower stops with an internal error if the transformer is out of service or
    open at the generator, or if the two are not at one bus, and with
    `branch_results` for any fault at the generator.
35. **Another generator at the busbar of a unit is refused**, unless it names the
    same transformer and has the same factors; pandapower gives it the factor
    of the unit without a word.
36. **A three-winding transformer one of whose windings lies between the two
    others is calculated**, as in a power flow ([M2](M2.md#behaviour-of-pandapower-found-in-m2),
    difference 31), in all three sequences.
37. **An impedance as good as zero is refused** where the rounding of double
    precision beside it would decide the current, in any of the three
    sequences. The matrix holds the sum of the admittances at a bus to 1e-16 of
    itself, and that is what the lines there amount to beside 1e-14 ohm. 5 km
    and 3 km of line at 110 kV joined by such an impedance in place of a closed
    switch, a fault between them, in kA (`perunit` as it was until 2026-12-30):

    | | switch | 1e-10 ohm | 1e-12 | 1e-13 | 1e-14 | 1e-15 | 1e-18 |
    |---|---|---|---|---|---|---|---|
    | pandapower | 4.5503 | 4.5503 | 4.5496 | 4.5611 | 4.1944 | 7.1360 | 28.3621 |
    | perunit, before | 4.5503 | 4.5504 | 4.5548 | 4.5433 | 3.9019 | 5.3680 | 30.1348 |
    | perunit | 4.5503 | 4.5504 | refused | refused | refused | refused | refused |

    Refused is what can be off by more than a thousandth: an impedance below
    about 2e-12 of the one that the fault sees, 3e-11 ohm here, and larger ones
    where many are in a row. A fault that does not see it, in another part of
    the network, is calculated. The message names a bus at it. A closed switch
    without `z_ohm`, which joins its buses, is what is meant.

    What the d.c. component does is asked of the network at other frequencies.
    At low ones, for what is left of it late, a reactance is smaller, and a
    connection without any resistance is refused earlier: here below 1e-9 ohm
    for `ith` of the sources at one second, 1e-8 ohm at ten. At high ones, for a
    peak soon after the fault, everything but a resistance is larger. So with
    `branch_results` and `ip` or `ith` one without any reactance is refused
    below 2e-8 ohm, for any duration, and a hundred of them in a row below 2e-6
    ohm each. With a resistance of a tenth of its reactance the limit stays
    where it is.

    The zero sequence of a network whose neutral is isolated or compensated
    sees thousands of ohms, and connections of 1e-6 ohm, which are in use,
    would be too small beside them. What goes to earth is added up by itself
    there, and the solution improved with it until nothing of the rounding is
    left: a hundred connections of 1e-6 ohm in a row before 100 km of line at
    110 kV and a coil that leaves 5 % of what the line charges change nothing.
    Refused is one below 2e-9 ohm there, and one with a ratio below 2e-7 ohm:
    of what that has to earth at its two ends a small difference is left, which
    nothing can improve. What flows through the connection itself follows from
    the difference of two voltages and is known to 0.01 A at 2e-9 ohm, and to
    less by as much as it is larger. A coil that is tuned exactly leaves
    nothing for the fault, and less than a thousandth of its own current may be
    written there.
38. **The peak current of a line that converters turn round is that of the
    higher half-wave.** What they feed in, `I2`, has no d.c. component; that of
    what the network drives, `I1`, is `(kappa - 1) I1` at the peak. Where `I2` is
    against `I1` and larger, the d.c. component is against what alternates, and
    `sqrt(2) |kappa I1 + I2|` is less than the peak of the alternating current
    alone. perunit takes the higher of `kappa` and `2 - kappa` times `I1`, for the
    sources too. A feeder of 300 MVA at 20 kV, converters of 50 MVA behind 3 km of
    line and the fault behind 25 km more: 0.325 kA in the first line, which is
    0.459 kA at its crest, and `ip_ka` is 0.847 kA; pandapower has 0.078. The current
    of the fault is not concerned, in which the two add by magnitude.
39. **What converters take away from the current of a line takes nothing away
    from the heat of its d.c. component**, which is that of `I1` alone. The
    standard's `I"k sqrt(m + n)` with what is left for `I"k` would have it so,
    in pandapower too. Where `|I1 + I2|` is less than `|I1|`, as in most lines
    between a feeder and a converter on the way to the fault, `ith_ka` is
    `sqrt(|I1 + I2|^2 + m |I1|^2)`: 0.432 instead of 0.337 kA for 0.1 s in the
    example before this, 1.641 instead of 1.608 kA with converters of 20 MVA and
    the fault behind 10 km. Where the converters add to the current of a line the
    standard's formula stays: it is on the safe side then, and above that of the
    source behind the line, which has the heat of its own d.c. component. In an
    unbalanced fault this is so in every phase, and the largest of the three is
    written. (For the sources it was the largest alternating current of any phase
    with the largest d.c. component of any until 2026-12-31. A feeder of 300 MVA at
    20 kV beside converters of 20 MVA, an earth fault behind 28 km of line: 0.861
    instead of 0.769 kA for 0.1 s.)

Refused by name where pandapower computes something or fails obscurely: a
DC line in service (pandapower stops with an internal error); a
`generator_type` it does not know; data that is missing for a source in
service; and since 2026-12-29, in a power flow too, a line of negative
length, a line between buses whose nominal voltages differ by more than
10 % (a 2 km line from a 10 kV to a 0.4 kV bus gave 222 kA), and an open
switch of a three-winding transformer at a bus that several of its windings
share, unless all of them are open ([M2](M2.md#behaviour-of-pandapower-found-in-m2),
difference 29).

## Breaking current

`calc_sc(ib=True, tmin_s=...)` writes what is left of a fault when the
contacts of a circuit breaker part, `tmin_s` seconds after it began (the
minimum time delay: the shortest time of the relay plus the opening time of
the breaker). `ib_ka` is the symmetrical breaking current of clause 9,
`idc_ka` the d.c. component at the same moment, clause 10, for a fault that
begins at the worst one. Their ratio `idc / (sqrt(2) ib)` is what the rated
d.c. component of a breaker is compared with.

**What decays.** Only what machines feed in, and only if it is more than twice
their rated current in the beginning. With `x` for that ratio:

| `tmin_s` | `mu`, synchronous machines | `q`, asynchronous machines, times their `mu` |
|---|---|---|
| 0.02 | `0.84 + 0.26 exp(-0.26 x)` | `1.03 + 0.12 ln m` |
| 0.05 | `0.71 + 0.51 exp(-0.30 x)` | `0.79 + 0.12 ln m` |
| 0.10 | `0.62 + 0.72 exp(-0.32 x)` | `0.57 + 0.12 ln m` |
| 0.25 and more | `0.56 + 0.94 exp(-0.38 x)` | `0.26 + 0.10 ln m` |

`m` is the rated active power in MW per pair of poles. Neither factor is above
1, and `q` is not below 0, where the logarithm takes it for a small motor (50 kW
with one pair of poles after 0.25 s). Between two delays they are linear. A
delay below 0.02 s is refused, since the standard has no factors for it.
Network feeders, converters and doubly-fed generators keep their current. A
motor without a number of pairs of poles has one, and so has an asynchronous
static generator, with its apparent power for the active one: both make the
current decay more slowly.

**Where these numbers come from**, since the text was not at hand:

- `mu`: from memory. The four curves stand in a comment in the source of
  pandapower 2.14.11 (`shortcircuit/currents.py`) too, and the one for 0.10 s
  reproduces the values that pandapower's tests give for the network of
  IEC TR 60909-4 with its power station units
  (`python/tests/test_iec60909_4.py`). That nothing decays up to `x = 2` is quoted from
  GB/T 15544-1995, that values between the curves may be interpolated from a
  secondary source.
- `q` for 0.02 s and 0.05 s: quoted from GB/T 15544.1-2013, which is
  IEC 60909-0:2001. For 0.10 s it reproduces the same values. **For 0.25 s it
  is from memory only**, and no search found it. It counts from 0.10 s on,
  for motors that feed the fault with more than twice their rated current.
- The factors are said to hold for turbine and salient-pole generators and
  for synchronous condensers, with rotating exciters or with static ones, the
  latter for a delay below 0.25 s. **perunit does not know the excitation.**
  For others, such as the compound excitation of small sets, take `ikss_ka`.

**How it adds up.** The standard has two ways, and the numbers differ:

- Every source has a way of its own to the fault (`topology="radial"`):
  `Ib = sum mu_i q_i |I"k,i|`, the currents as the fault has them, on its
  voltage level.
- The sources have common ways (`"meshed"`): `Ib = I"k - sum dU"_j /
  (c Un / sqrt(3)) (1 - mu_j q_j) I"k,j` over the machines, as phasors, with
  the voltage `dU"_j = j X"_j I"k,j` across the reactance of the machine
  (that in its impedance, with `K_G`). Where one gives less the others give
  more.

`topology="auto"`, the default, decides for every fault: common ways if some
part of the network without the faulted bus holds more than one source, or if
several sources feed a fault that has an impedance itself. This is a rule of
perunit's, not a quotation. It is what the values for the network of
IEC TR 60909-4 and the smaller ones in pandapower's tests follow, some of
which come from the first sum and some from the second. What is less than a
hundredth of the fault does not decide: neither a source that feeds in less,
nor an impedance that is less and that all have in common on their way. Behind
such a one the rule looks from where the ways part, so that ten metres of cable
between the busbar and the fault do not change the sum.

Neither is on the safe side of the other: in 400 random stations the second lies
between 16 % below the first and 20 % above, since it adds phasors and the first
magnitudes. Both can come to more than the initial current, and **`ib_ka` is
`ikss_ka` then, whichever of the two it is**: the first for the reason just
named, if little has decayed (174 of the 2,480 faults in these stations after
0.1 s, by up to 7.7 %; a feeder of 100 MVA with `R/X` = 1 beside a generator of
12 MVA at one busbar of 10 kV, after 0.02 s: 9.596 kA, where the magnitudes add
to 9.765), the second where a line of much resistance leads to a machine, since
`j X"_j` turns what it takes away until it adds to the current of the fault (one
of the 2,480; by up to 2.3 % in 500 random networks of 0.4 kV with motors at the
end of long cables: 2.346 kA, for which the formula gives 2.399, with a feeder of
1.2 MVA and two motors of 100 kW behind 340 m of 0.64 + j0.08 ohm/km). Unlike
transformers in parallel leave no single ratio between a
source behind them and the fault. The first sum then takes that of one of the
ways, and corrects the shares of all such sources together so that they and the
others make up the initial current. Which way it is depends on the order of the
rows, and `ib_ka` with it: 9.900 to 9.921 kA in a test.

**The d.c. component** is solved for, whichever of the two sums `ib_ka` is. In a
network of resistances and inductances it is a sum of exponentials, one for every
loop with a time constant of its own, and what is left of it at one moment
follows from the impedances of the network at four complex frequencies: its
Laplace transform is known without the time constants, and a rational function
of eight poles stands for the exponential one, off by no more than 2.4e-8 of the
first peak `sqrt(2) I"k` (L. N. Trefethen, J. A. C. Weideman and T. Schmelzer,
Talbot quadratures and rational approximations, BIT Numerical Mathematics 46,
2006, [doi:10.1007/s10543-006-0077-9](https://doi.org/10.1007/s10543-006-0077-9)).
No step of time is taken and nothing is estimated from one `R/X`. The fault begins
at the worst moment. The resistance of a generator is that of its armature here,
not the fictitious one that stands for the decay of the peak: `X"d / (2 pi f R)`
should be the time constant `Ta` of the armature on its data sheet.

The standard's own method for meshed networks is an estimate: method C at an
equivalent frequency that goes by the time, `idc = sqrt(2) I"k exp(-2 pi f t R/X)`
with

| `f t` | below 1 | below 2.5 | below 5 | 5 and more |
|---|---|---|---|---|
| `fc / f` | 0.27 | 0.15 | 0.092 | 0.055 |

(quoted; at an edge the lower frequency, and 0.055 beyond 12.5, where the table
ends). **`topology="meshed"` writes this value**, for whoever has to show the
standard's formula. It is far off where a component of long time constant hides
behind one that is soon over, and it is on neither side for sure. Against the
exact transient, all 370 faults of 60 random stations at eight times from 0.02 s
to 0.5 s, as a share of the first peak:

| `X"d / R` of the generators | Method C | the same from 0.25 s on | Solved |
|---|---|---|---|
| 5 to 62, as drawn | -2.7 to +26 % | -2.7 to +0.8 % | 2.3e-8 |
| 15 to 40 | -2.3 to +26 % | -2.3 to +1.5 % | 2.3e-8 |
| 40 to 80 | -7.4 to +29 % | -7.4 to +5.5 % | 2.3e-8 |
| 80 to 150 | -14 to +30 % | -14 to +10 % | 2.3e-8 |
| 150 to 300 | -23 to +34 % | -23 to +13 % | 2.3e-8 |

The low side at long delays is the one that matters, and it goes with the
resistance of the generators: 80 to 150 is where large machines are.

**No current zero.** Beside a large generator the d.c. component can stay above
the peak of the symmetrical current for some periods, and a breaker has
nothing to interrupt the current at. `calc_sc` names the buses, and the sources
too, since a circuit breaker between a generator and its busbar carries the
current of the generator or that of all the others and never their sum: at the
terminals of a unit of 125 MVA with a time constant of 0.32 s behind 8000 MVA,
0.05 s after the fault began, the d.c. component of the fault is 0.86 of the
peak of its symmetrical current, and that of the generator 1.11. Sources at the
faulted bus are looked at in every run, all others with `branch_results`; what
comes to the fault through a line or a transformer is not looked at on its own.
How long it lasts, and what an arc makes of it, is a matter for a transient
calculation and for the standard for generator circuit-breakers,
IEC/IEEE 62271-37-013.

**Unbalanced faults**: the standard neglects the decay (quoted by others from
9.2), so that `ib_ka` is `ikss_ka`. The d.c. component is that of the largest
current of a line, and decays as that of the three-phase fault, as the peak
factor is that of the three-phase fault; with an earth path of much resistance
it is over sooner. None of this knows the zero sequence, nor a negative
resistance there, which the equivalent of a network can have and with which it
would [grow](#the-current-of-a-single-source).

### The current of a single source

With `branch_results` every source has values of its own. They are what a
circuit breaker or a current transformer on its way sees, and not those of the
fault scaled down: the `R/X` of a feeder of 250 MVA beside a generator of 20 MVA at
10 kV changes the peak of the fault, but not that of the generator, on whose way
the feeder is not.

| Column | From |
|---|---|
| `ib_ka` | what the source has left: `mu` or `mu q` times the current that the voltage at the fault drives through it, and what converters drive through it as it was |
| `idc_ka` | its share of the d.c. component as solved for, whatever `topology` says |
| `ip_ka` | the highest peak within ten periods, for the worst moment for the fault to begin, given to one loop: `kappa = 1.02 + 0.98 exp(-3 r)` for the `r = R/X` of the resistance and the inductance whose current has the same |
| `ith_ka` | the heat of the d.c. component within `tk_s`, given to one loop in the same way: `m` of the standard for the `r` whose d.c. component makes as much |

The standard's `kappa` and `m` are made for one resistance and one inductance. What
a source has of a fault beside others has a d.c. component of several parts, each
with a time constant of its own: some of it stays when the rest is gone, and where
other sources hold the voltage on its way at another angle it can grow at first, to
1.8 times the alternating current in one of the tests. So its course is solved for,
from the impedances at 22 complex frequencies for the peak and 19 for the heat
(J. A. C. Weideman and L. N. Trefethen, Parabolic and hyperbolic contours for
computing the Bromwich integral, Mathematics of Computation 76, 2007, 1341-1356,
doi:10.1090/S0025-5718-07-01945-X), with the fictitious resistances of the
generators. No exponential in it is off by more than 1.6e-4. The peak is looked for
from 1/256 of a period on: that of a source behind a cable of much resistance can
be over within a millisecond. A source alone has the standard's formulas by this. A
peak or a heat that no loop has, because the d.c. component is above the alternating
current for long, is its own factor, and `kappa` and `m` are above 2. Neither
`topology` nor `kappa_method` has a say in it; they are about the fault.

**With converters in the network** a part of the current of a source is
theirs. They keep it up, so it does not decay, and `mu` goes by the other
part, as in the breaking current of the fault itself. Mostly they hold the
voltage at the source and make its current smaller, and `ib_ka` is less than
`mu q` times `ikss_ka` then. A motor of 2 MW (two pairs of poles, `cos phi`
0.88, efficiency 0.96, 5.5 times its rated current) beside a feeder of 50 MVA
and converters of 20 MVA with `k` = 1.2, at 10 kV, feeds a fault behind 0.6 km
of line (0.1 + j0.3 ohm/km) with 0.716 kA, and has 0.102 kA left after 0.25 s,
not `mu q` = 0.179 of it, 0.128 kA. Without the converters it is 0.746 and
0.132 kA. For the breaker of such a source the larger of `ib_ka` and `ikss_ka`
is on the safe side.

**A negative resistance or reactance**, which the equivalent of a network can have,
need not matter: what lies in a loop with it can make up for it, as in the star that
stands for a three-winding transformer. Where it does not, a part of the d.c.
component grows without end. All parts decay if the resistances and the inductances
over the loops of the network, that of the fault among them, are positive definite
matrices, and that is what perunit looks at, from the signs of the pivots of the
admittance matrix at real numbers in place of `j w` (growth by less than 3 % in a
second passes for none). Where they are not, a fault or a source that would see the
same to 1e-4 if the negative values were positive is taken to have nothing of what
grows. For all others `ip_ka`, `ith_ka` and `idc_ka` are NaN but for a source at the
bus of a bolted fault, which has a loop of its own; `ip_ka` and `ith_ka` of the fault
itself stay, by the factors of the standard, which do not know of any of this. A
warning says all of it and names the elements.

In 2,600 random networks of 2 to 10 buses with such elements, whose exact transient is
known, 6,419 of 9,947 faults and sources have values. In none of these does a growing
part have more than 2.6e-4 of the current, and `idc_ka` is within 2.4e-3 of the first
peak of what the other parts leave. Of the 3,528 without, 582 have no growing part
either: they see an element whose negative value is made up for, in a network where
something grows elsewhere. In case9241pegase, where 91 lines and transformers have a
negative resistance or reactance, 6,692 buses of 9,241 have an `idc_ka`, off by at most
2.4e-4 of the first peak from that with positive values.

Until 2026-12-30 only a necessary condition was looked at, the angle of what a fault
sees at a few complex frequencies. In 2,000 networks of this kind it noticed 387 of 875
faults of which a part grows, and 1,218 of 1,811 sources had an `ip_ka` there: 4.4 and
2.2 kA for two feeders behind -0.08 + j0.08 per unit, whose d.c. component grows by
113 per second. Before that `ip_ka` and `ith_ka` went by the factors of the fault
without a word.

Against the exact transient, a fault at every bus of 24 random stations, bolted
or through an impedance, each station with four kinds of data (as drawn, with a
feeder of `R/X` from 0.3 to 2, with unlike machines and lines, with little
resistance), every source with more than a thousandth of the fault:

| | Sources at the fault | Sources elsewhere | Of these, more than a tenth of the fault | All of them by the factors of the fault |
|---|---|---|---|---|
| `ip` | -0.3 to +1.2 % | -0.4 to +2.4 % | -0.4 to +1.8 % | -51 to +68 % |
| `ith`, 0.05 s | +0.3 to +2.1 % | -1.7 to +9.7 % | -1.7 to +7.6 % | -39 to +41 % |
| `ith`, 0.1 s | +0.5 to +1.1 % | -0.7 to +4.7 % | -0.5 to +3.7 % | -38 to +34 % |
| `ith`, 0.5 s | +0.1 to +0.6 % | -0.1 to +1.2 % | -0.1 to +1.2 % | -32 to +16 % |
| `ith`, 3 s | 0 to +0.1 % | 0 to +0.8 % | 0 to +0.8 % | -10 to +3 % |

What is left is the standard's: for one loop alone its factors are within -0.4 and
+2.0 % at the peak and within -0.5 and +2.5 % in the thermal current at 0.05 s, at
most 1.1 % too high from 0.2 s on. That short faults are on the high side is
because `m` does not count that the d.c. component is against the alternating
current at first. The factors of the fault itself, by method C at 0.4 of the
frequency, are within -4.9 and +3.5 % at the peak, and in the thermal current
within -6.8 and +1.2 % at 0.1 s, -8.3 and +0.3 % at 0.5 s: **too low where a part
of long time constant hides behind others**, as in networks of little resistance.

Until the last review `ip_ka` went by what is left of the component after half a
period, and `ith_ka` by the same, but by no `r` below the lowest `R/X` of any
element. One instant does not tell the heat: two feeders of the review had
2.25 instead of 3.49 kA and 2.26 instead of 1.83 kA for a fault of 0.1 s. And an
element without resistance anywhere, in a dead end or in an island of its own,
made it `sqrt(3) I"k` for every source and any duration.

Until the review of that repair the search for the peak began an eighth of a period
after the fault. That is too late for what a ring of thin cables gives on its longer
way: of 4,000 sources in 2,000 random rings of two feeders, with cables of `R/X` from
0.1 to 20, 307 had a peak too low by more than 1 %, by 80 % at worst. Most of them had
a small share of the fault; of the 2,088 with more than half of it 10 were too low, by
18 % at worst. Two feeders of 16 MVA at 0.4 kV with 200 m of 16 mm2 copper between
them, and the fault behind another 100 m at the first: 0.145 instead of 0.343 kA from
the second. The peak of the fault itself does not go by this search.

Two limits:

- **The peak of a generator is the standard's**, with the resistance of 0.05, 0.07
  or 0.15 `X"d` in place of the armature's, which makes up for the decay of the
  symmetrical current within the first period. Without that decay it would be 6
  to 8 % higher at the terminals of three units of 60 to 300 MVA.
- **The peaks of the sources add to more than `ip_ka` of the fault**, which goes by
  one factor for all. Where every source has a way of its own, the standard adds
  partial peaks (from memory, not confirmed), and PowerFactory does in the
  off-grid mode of the study. perunit does not write that sum; it follows from the
  rows of the sources: 45.78 instead of 45.46 kA for the feeder and the generator
  above with `R/X` = 0.5 of the feeder, 41.37 instead of 38.01 kA with 2.

## Power station units

A generator and the transformer that joins it to the network are corrected
together for the highest currents (6.7.1 with and 6.7.2 without an on-load tap
changer; for a fault between the two 7.2.2 and 7.2.3). What says so:

| Column | Meaning | Left empty |
|---|---|---|
| `gen.power_station_trafo` | the index of the transformer; the name alone makes the unit | no unit: `K_G` and `K_T` |
| `trafo.oltc` | whether the transformer has an on-load tap changer | it has none |
| `gen.pg_percent` | `pG`, the range within which the voltage is regulated; not read with an on-load tap changer | 0 |
| `trafo.pt_percent` | `pT`, the range of an off-load tap changer one of whose taps is in permanent use; not read with an on-load one | 0 |
| `trafo.power_station_unit` | the mark that the transformer is that of a unit and has no `K_T`. It adds nothing where a generator names it, and serves for units without a synchronous generator | no |

The factors go by the place of the fault:

| | With an on-load tap changer | Without one |
|---|---|---|
| **Fault elsewhere**, also behind the transformer for the auxiliaries: generator and transformer | `K_S = (UnQ / UrG)² (UrTLV / UrTHV)² c_max / (1 + abs(x"d - xT) sin φ)` | `K_SO = UnQ / (UrG (1 + pG)) UrTLV / UrTHV (1 - pT) c_max / (1 + x"d sin φ)` |
| **At the voltage of the generator**: the generator | `K_G,S = c_max / (1 + x"d sin φ)` | `K_G,SO = K_G,S / (1 + pG)` |
| the transformer | 1 | 1 |
| the voltage of the source | `c UrG / √3` | `c UrG / √3` |

`UnQ` is the nominal voltage of the network at the high-voltage side, `x"d` and
`xT` are per unit of the rating of generator and transformer, each of its own. In
the zero sequence the factor applies to the impedance of the transformer, not to
what is between its star point and earth. For the lowest currents every factor is
1; the voltage at the generator stays `c_min UrG / √3`.

No one set of impedances holds for both rows, so that every unit with a fault at
its generator has one more network, compiled and factorized with the others. The
results are in one table all the same.

**What belongs to a unit.** Every bus that lines, reactors and closed switches
join to the generator is at its voltage. An impedance element is a reactor if it lies
between two buses of one nominal voltage and has neither a ratio nor an angle; with
one of these it stands for a transformer. Several equal generators on one transformer
are one unit if each names it; with other values per unit, or another rated
voltage, they have no factor in common and are refused, and so is a generator at
that busbar that belongs to no unit. A generator whose transformer is out of
service or parted from it is one on its own, with `K_G`; one whose transformer is
open at the network runs on its auxiliaries, at its rated voltage, and stays what it
is. The transformer has no `K_T` in any of these cases: it does not become one of
the network when its generator stops.

A generator in operation that names a transformer it cannot belong to, since its bus
is not at the voltage of the low-voltage side, is refused. One that is out of service
is not, and its name counts for nothing: the transformer stays one of the network,
with `K_T`.

A circuit breaker at the generator carries the current of the generator or that of
the network, not their sum: with `bus` at the generator and `branch_results=True`
the one is in `res_gen_sc` and the other in `res_trafo_sc`, with `ib_ka` in the
former.

**Where this comes from**, since the text was not at hand:

- `K_S` and `K_SO`: GB/T 15544.1-2013 (identical to IEC 60909-0:2001) as others
  quote it, and pandapower. `K_G,S` and `K_G,SO` for the fault at the generator,
  that the transformer of a unit has no `K_T`, and that the factor applies to the
  zero sequence without the impedance in the neutral: quoted by others.
- **Which voltage level `c_max` belongs to is a conclusion**, not a quotation: the
  factor is made so that `c` cancels against that of the voltage source at the
  fault it is for, as in `K_G` and `K_T`.
- `xT` is per unit of the rating of the transformer, as pandapower has it.
  PowerFactory relates it to that of the generator, which makes up to 0.6 % for a
  set of 33.75 MVA behind 25 MVA.
- **At the busbar of the auxiliaries** `K_S` and `K_SO` are used as for any
  fault elsewhere, and pandapower does the same. Others quote for the supply of
  the auxiliaries `K_G,S` together with a factor for the transformer,
  `K_T,S = c_max / (1 - xT sin φ)` (without an on-load tap changer both divided by
  `1 + pG`). With these the current there is between 0.4 % higher and 4.4 % lower,
  in the median 0.8 % lower (200 000 random units from 25 to 1000 MVA, the
  transformer for the auxiliaries with 5 to 12 % of the rating). At the generator
  the network's share would be smaller too, by `K_T,S` above 1; it is written
  without the factor, which is the higher value and the one PowerFactory has.

**Checked against**

| What | Compared with | Result |
|---|---|---|
| The network of IEC TR 60909-4 with its two units: `I"k`, `S"k`, `ip`, `Ib` at ten buses, line-to-line faults, parts of it, earth faults with one unit | PowerFactory's values in pandapower's test suite | within their rounding, `Ib` within 1e-4 relative |
| The off-grid mode of the study, where PowerFactory finds units by itself: 200 three-phase faults for the highest and 200 for the lowest currents, `I"k` and `ip` | three exports of PowerFactory | 1e-6, with `xT` in `K_S` related to the rating of the generator, as PowerFactory has it (up to 0.6 % otherwise), and the peaks of generator and motor added where nothing else feeds a fault (0.02 % otherwise) |
| 512 faults of 80 random stations with 166 units, half of the faults at a generator, some of these behind a cable: `I"k`, `Ib`, `idc` | dense matrices by hand | 5e-13 relative |
| 428 three-phase and line-to-line faults of 40 of these, every column; the currents of lines and transformers for 262 faults outside of units | pandapower | 1e-14 and 1.5e-13 relative |

The row of lowest currents that the suite has for the network of IEC TR 60909-4 has
the factors in it. With them worked into the data by hand it is met as well.

**Not there**: a transformer with three windings as that of a unit (the generator
has `K_G`, the transformer `K_T`); generators with different data on one
transformer; the excitation, on which the steady-state current depends.

## What it says beside the numbers

Since 2026-12-29 `calc_sc` raises a `UserWarning` for what its tables do
not show, limited to the parts of the network with the buses asked for
(`perunit_compile::Caveat`). pandapower is silent in all of these cases.
No number changes.

| Said when | Why it matters |
|---|---|
| Highest currents, and a storage, an extended ward or a static generator that is neither a source of current nor asynchronous is in service | they feed a fault and are left out: a battery of 22 MVA with `k = 1.2` is 1.45 kA at 10.5 kV |
| Only converters, motors or extended wards supply a part of the network | the method has no source of voltage there; the results are NaN and not zero |
| An earth fault that a generator feeds through a row of `net.earthing` with `x0_ohm` of zero, whatever `r0_ohm` is | no machine has no zero-sequence reactance, and its current is too high. Tables made before `x0_ohm` had to be given hold zeros |
| Highest currents, and a transformer is the only way from a generator at its low-voltage side to the other sources, with no other source on this side and no consumption above a tenth of the generator's rating, transformers for own needs and what is behind them included | a power station unit in all but name. `K_G` and `K_T` apply and not `K_S`, `K_SO`. What the unit feeds is then, for usual data of a 100 MVA unit at 110 kV, 17 % lower to 14 % higher than with `K_S` and 11 % lower to 7 % higher than with `K_SO`; for a diesel set behind 0.4/10.5 kV 1 to 8 % lower. The name of the transformer in `gen.power_station_trafo` makes it a [unit](#power-station-units) |
| Highest currents, and a unit has an external grid or another transformer to a higher voltage at its busbar, also while its generator is out of service | the factors are those of a generator with no other way to the network. Two transformers of 40 MVA, 115/10.5 kV, that feed one busbar of the network have 34.25 instead of 34.64 kA there when a generator that is out of service names one of them, for want of `K_T` |
| Highest currents, and a transformer is taken for that of a unit, being marked with `power_station_unit` or named by a generator that is not in operation, beside a generator in service that does not name it | the transformer has no `K_T`, and the generator `K_G` |
| `topology="radial"` gives a peak factor more than 1 % below that of method C | `R/X` at the fault holds for one path from one source. With a grid of 300 MVA at 10 kV and a generator of 10 MVA behind 5 km of cable `ip` is 4 % too low at the bus of the grid and 22 % at that of the generator |
| A negative resistance or reactance, for which what lies in a loop with it does not make up, is near a fault | a part of the d.c. component grows ([The current of a single source](#the-current-of-a-single-source)). `idc` is NaN, and so are `ip` and `Ith` of the sources that it reaches; those of the fault are by the factors of the standard, which do not know of it, or NaN where the `R/X` they go by is negative. `I"k` and `Ib` stay |
| The d.c. component is above the peak of the symmetrical current when the breaker opens, of a fault or of what one source feeds in | the current has no zero to be interrupted at ([Breaking current](#breaking-current)). Sources at the faulted bus are looked at always, others with `branch_results`, and none whose d.c. component is below a hundredth of its first peak |
| `parallel` above 1 with `rn_ohm` or `xn_ohm`, line-to-earth faults | one impedance for all neutrals, as in pandapower |
| Converters raise the current of an unbalanced fault by more than 5 %, or with `branch_results` the voltages during one that draws none, although the positive-sequence voltage, with what they feed in, is no lower than before the fault (a neutral earthed through a resistor or a coil, or isolated; converters that are strong against the network) | they are counted with `k In`, which they feed when the voltage falls: 0.40 kA become 1.22 kA behind 50.5 ohm at 35 kV in the study's off-grid mode ([S](S.md#limits-of-the-method-whatever-the-implementation)) |
| Transformers in a loop whose vector groups do not add up, three-phase faults | the fault leaves them out and is calculated as if they did; in operation they drive a current around the loop. An unbalanced fault is refused |
| An impedance element that can be a line or a transformer off its nominal ratio, for want of a resistance or because the conductances of its legs are only part of what its ratio needs; also in a DC power flow | it is taken for what it is nearer to, without resistance for a line (difference 22) |
| The rated voltages of a transformer fit its buses better with two of them exchanged; also in a power flow | it is calculated as it stands, connected the wrong way round |
| A line or a switch joins two nominal voltages less than 10 % apart; also in a power flow | voltages in per unit pass unchanged, as through a transformer |

## What it does not do

- **Unbalanced faults** (line-to-earth, line-to-line, with earth) were not
  part of M2S. They exist since 2026-12-18: [report S](S.md).
- **Power station units** (`K_S`, `K_SO`) were refused. They exist since
  2026-12-30: [above](#power-station-units), and what is not there of them.
- **The superposition method** with the voltages of a power flow
  (`use_pre_fault_voltage`) is not an option of `calc_sc`; since 2026-12-29
  `perunit.calc_fault` is that method ([K4](K4.md)).
- **The steady-state current `Ik`**, which pandapower does not compute
  either. Its factors `lambda` for generators are curves over the saturated
  synchronous reactance and the excitation, which the model does not hold.
- **`Ith` near a generator.** `ip` and `Ith` are those of a fault far from
  generators (`n = 1`): the decay of a generator's contribution is not in
  `Ith`, which is then too high rather than too low.
- **Method B with `topology="auto"`**, which needs a search of all paths
  from a bus to the sources.
- **Series capacitors.** A negative reactance is a negative inductance at every
  other frequency than that of the network, as in the equivalent of a network. A
  capacitor on the way to a fault leaves no d.c. component but a current that
  swings at a frequency of its own. Where it takes away 30 to 70 % of the
  reactance of 100 km of line at 110 kV, `ip_ka` is 2 to 5 % too low and `ith_ka`
  for 0.1 s 1 to 3 %, and 1.2 to 2.2 kA still swing after 0.05 s where `idc_ka` is
  0.13 to 0.01 (integrated in time, 2026-12-31). `ikss_ka` is right as long as
  nothing bypasses the capacitor.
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
| 120 random meshed networks of two voltage levels in which transformers are written as impedance elements with 5, 6, 8, 9 and 10 digits and as `float32` (2026-12-30) | the same networks with transformers, `I"k` at every bus | equal within what the digits allow: 1e-7 with ten digits, 1e-3 with six, 1e-2 with five |
| 105 random networks with impedance elements of any angle in loops with transformers (2026-12-29) | `calc_fault` of the network without load, which has every angle in its matrices | equal, 1e-14 |
| Network of IEC TR 60909-4 without generators, `I"k` and `ip` by method C at five buses | values from PowerFactory, as given in pandapower's test file | largest difference 9e-5 kA in 40 kA |
| The feeder alone | its own short-circuit power | exact |
| A fault's branch currents | sum to the fault current; voltage zero at the fault | to 1e-9 |
| Breaking current (2026-12-30) | dense matrices by hand: generators and motors at every delay; 3,555 faults of 600 random stations, each with both ways of adding up and with the rule that chooses, some with a fault impedance, at 50 and 60 Hz | 1.2e-14 relative |
| D.c. component as solved for (2026-12-30) | the exact transient of the network of resistances and inductances, from its eigenvalues: every fault of 60 random stations with five kinds of generators at eight delays, bolted and through an impedance, and the shares of 1,795 sources | 2.4e-8 of the first peak |
| Currents of the sources (2026-12-30) | hand calculation of five kinds of sources at two buses; Kirchhoff's law at the buses of 118 random networks for three-phase faults (without those of three-winding transformers, whose currents have no angles in that table), and for every line and sequence at the buses of 109 for unbalanced ones | 1e-11 relative; 1.3e-13 kA |

Tests: `python/tests/test_calc_sc.py` and `test_iec60909_4.py`, 60 of the
random networks for buses and 60 for branches among them; since 2026-12-29
`test_sc_standard.py` for what the standard has and pandapower has not, by
hand calculation, and since 2026-12-30 `test_sc_sources.py` for what the
sources feed in, `test_sc_breaking.py` for the breaking current and
`test_sc_units.py` for power station units; unit tests of the solver and of the
standard's factors in the crates.

The check against PowerFactory's values is in the test suite since the
project lead decided on the port: `python/tests/test_iec60909_4.py`, with
the network taken from pandapower's `test_iec60909_4.py` (BSD-3-Clause,
licence beside the test) at the commit and file hash that the lead's
collection of cases (`BMGBMZZZZZ/cases`, `public/iec60909`) pins. That
collection holds no network data of its own for IEC 60909: it runs
pandapower's tests on the full network, with power station units and with a
line-to-line fault, neither of which perunit modelled then. Of the upstream
tests only the one without generators was run here at first;
since 2026-12-30 all that have power station units, line-to-line faults and faults
to earth are met too.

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
unit are said to take no `K_T` (6.8.1, a quotation by others). Since 2026-12-30
the column `trafo.power_station_unit` says so, and a transformer that is marked
has no factor; one that is not takes it as before. What others say of `K_S` and
`K_SO` and what is concluded is under [Power station
units](#power-station-units). How a storage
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
