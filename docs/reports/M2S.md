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
  were equal. Differences are below 1e-8 relative, most below 1e-13.
- **Twelve deliberate differences** from pandapower, listed below, most of
  them pinned by tests.
  *Since 2026-12-23 the thermal current is perunit's own in two more
  places, differences 14 and 15 below: above a peak factor of 1.99, and
  under method B. Where this report says that `Ith` equals pandapower's,
  that holds outside these two; the tests compare it with pandapower's
  put right for them first (`python/tests/thermal_current.py`). What is
  open about method B since then is row 8 of
  [Open against the standard](#open-against-the-standard), and what is
  open about a reactance below zero at the fault is row 9. Two reviews
  of the same day, what was corrected after them and how that was
  verified:
  [Review of the differences 14 and 15](#review-of-the-differences-14-and-15).*
- **Seven places where perunit and pandapower agree and the reviewer
  doubts that both follow the standard**, listed under
  [Open against the standard](#open-against-the-standard). The first of
  them changes the lowest currents by up to 2 %. None was checked against
  the text of the standard, which was not at hand.
- **One check that does not go through pandapower's code**: the meshed
  network of IEC TR 60909-4 without its generators, against values from
  PowerFactory. Agreement to the four decimals given.
  *Corrected 2026-12-23: the values are in lists that pandapower's test
  file names `ikss_pf` and `ip_pf`. The file does not say what `pf`
  stands for, and pandapower 3.5.6 gives the same ten values, nine
  rounded and one cut off to the digits quoted. So this check is not
  shown to be independent of pandapower's code: see the
  [G report](G.md#where-the-quoted-values-come-from).*
- **Not done**: unbalanced faults, power station units, the superposition
  method, the breaking current. See [What it does not do](#what-it-does-not-do).
  *Since 2026-12-22 power station units are calculated and the complete
  network of IEC TR 60909-4 is compared with the values quoted for it:
  see the [G report](G.md).*
- An independent review was run on the code and found no wrong current
  at a bus; what it did find is under [Review](#review).

## What was built

| Layer | What | Where |
|---|---|---|
| Model | Columns for short circuit on external grids, generators, static generators, motors, lines, transformers | `perunit-model` |
| Compile | `compile_short_circuit`: the network as admittances for a fault. Lines and transformers go through the same generic models as for the power flow, with the parameters the standard prescribes. Sources become impedances to earth or sources of current. A second matrix holds the network at the equivalent frequency of method C | `perunit-compile/src/short_circuit.rs` |
| Numeric contract | `FaultProblem`: two admittance matrices, the voltage factor and the fault impedance of every row, current sources | `perunit-numeric/src/fault.rs` |
| Solve | `solve_faults`: one factorization, one solve per fault; complex systems as real ones of twice the size, so every LU backend serves | `perunit-solve/src/fault.rs` |
| Results | `res_bus_sc`; for one fault `res_line_sc`, `res_trafo_sc`, `res_trafo3w_sc` | `perunit-compile/src/short_circuit.rs` |
| Python | `perunit.calc_sc` | `python/perunit/_network.py` |

The layers hold: the solve layer sees matrices and rows and nothing of
feeders or transformers; the compile layer does not depend on the solve
layer (whoever calls both carries the numbers across).

What the element models do for a fault:

| Element | For a fault |
|---|---|
| Network feeder | `Z_Q = c Un² / S"kQ`, split by `R/X`; `c`, `S"kQ` and `R/X` of the case asked for |
| Line | series impedance only; for the lowest currents the resistance at `endtemp_degree`, 0.004 per kelvin from 20 °C |
| Two-winding transformer | short-circuit impedance, rated ratio, no magnetising branch, no vector group, no tap position; times `K_T = 0.95 c_max / (1 + 0.6 x_T)` for the highest currents |
| Three-winding transformer | the same for each pair of windings |
| Synchronous generator | `K_G (R_G + jX"d)` with `K_G = Un / (U_rG (1 + p_G)) · c_max / (1 + x"d sin φ_rG)`; for the peak current by method C the fictitious resistance 0.05, 0.07 or 0.15 `X"d` |
| Asynchronous motor | `Z_M = U_rM² / (I_LR/I_rM · S_rM)`, for the highest currents only |
| Asynchronous generator, doubly-fed generator | an impedance, by `generator_type` |
| Full-size converter | a source of the current `k` times its rated current, for the highest currents only |
| Impedance, switch with an impedance | as they are |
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
   reactances scaled in method C; pandapower scales one.
6. **Branch results are for one fault.** For faults at several buses
   pandapower writes per branch and per column the largest value over all
   faults, so that a row mixes faults; perunit asks for one bus. Where no
   current flows pandapower writes 1e10 for the lowest currents; perunit
   writes 0.
7. **`K_T` of a two-winding transformer is that of its rated values**, as
   in pandapower, also where a characteristic gives another short-circuit
   voltage for the tap position: this one is the same as pandapower and is
   listed because it was a choice.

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
    1 also holds for generators at buses joined by a switch.

Refused by name where pandapower computes something or fails obscurely: a
DC line in service (pandapower stops with an internal error); a
`generator_type` it does not know; data that is missing for a source in
service.

Added on 2026-12-22, after the review of the addendum of the
[S report](S.md#review-of-the-addendum):

13. **Whether a transformer has its nominal ratio is decided to 1e-12,
    not by equality.** Voltages and powers of branches are written only
    where every transformer has its nominal ratio. Until that review
    perunit tested its ratio, a product of four voltages, for equality
    with 1, and left the voltages out for transformers rated exactly at
    the nominal voltages of their buses at 110/30, 110/6, 110/6.3, 220/30
    and 20/0.69 kV, where pandapower writes them; there it now equals
    pandapower. pandapower tests its own ratio for equality with 1, which
    holds whenever the rated voltages are the nominal ones, and by
    rounding only where both windings are rated off by the same factor:
    of 133 such transformers with the rated voltages written out as
    decimal numbers it left the voltages out for 14 (121/6.6 kV at 110
    and 6 kV, for one) and wrote them for 119. perunit writes them for
    all, and for the one named they are pandapower's for the same
    transformer given at the voltages of its buses
    (`python/tests/test_calc_sc.py`).

Corrected on 2026-12-22, to make the code do what difference 8 says:

- **The limit of the peak factor of method B at a bus of exactly 1 kV is
  1.8, that of low voltage.** The voltage factors took 1 kV for low
  voltage from the start (difference 8), but the limit of method B
  (1.8 at low voltage, 2.0 above) was tested as "below 1 kV", as
  pandapower tests it, so a bus of exactly 1 kV had 2.0. The difference
  from pandapower is that of difference 8 and shows only there: at 1 kV,
  with `kappa_method="B"`, where `1.15 kappa` exceeds 1.8 (a ratio R/X
  below about 0.2); `ip_ka` is then lower than pandapower's by up to
  10 %, and `ith_ka` follows the peak factor. Nothing changes at any
  other voltage
  (`python/tests/test_calc_sc.py`).
  *Since 2026-12-23 `ith_ka` does not follow the peak factor of method B
  any more (difference 15 below): at a bus of exactly 1 kV, as at any
  other, it is found with the factor of `R/X` at the fault, and the
  limit of 1.8 is for `ip_ka` alone.*

Added on 2026-12-23, by decision of the project lead
([below](#decided-by-the-project-lead-2026-12-23)). Both are about the
thermal equivalent current `Ith = I"k sqrt(m + n)` with `n = 1`, where
`m = (e^(2x) - 1) / x`, `x = 2 f Tk ln(kappa - 1)`, is the heat of the
decaying aperiodic component over the duration `Tk` of the fault and
`kappa` the peak factor. The formula is written as it is recalled; the
text of the standard was not at hand. It is the mean over `Tk` of the
square of a component `sqrt(2) I"k e^(-t/tau)` in units of `I"k²`, with
`tau` such that the component is `kappa - 1` of its start half a period
into the fault, which a unit test integrates numerically; and pandapower
has the same formula.

14. **The factor `m` follows its formula up to a peak factor of 2.** At a
    factor of 2, a network without resistance, `x` is 0 and `m` is 2, the
    limit of the formula: `Ith = sqrt(3) I"k` whatever the duration. A
    factor above 2, which a ratio `R/X` below zero gives, is taken as 2:
    the formula would describe a component that grows. pandapower 3.5.6
    writes `m = 0` above a factor of 1.99, as perunit did until this day.
    Its thermal current is the initial current exactly where the decaying
    component is largest, and at `R/X = 0.00342`, where the factor is
    1.99, it steps from the initial current to 1.364 times it (`Tk` =
    1 s). Up to a factor of 1.99 nothing changed for a fault of a
    millisecond or more (three milliseconds at 16.7 Hz; shorter ones are
    under [Review of the differences 14 and 15](#review-of-the-differences-14-and-15)).
    `Ith / I"k` above it,
    by the methods that take the factor as it is (C, and
    `topology="radial"`), where pandapower has 1.000 throughout:

    | Peak factor | `R/X` | `Tk` 0.1 s | 0.5 s | 1 s | 3 s |
    |---:|---:|---:|---:|---:|---:|
    | 1.9901 | 0.00338 | 1.677 | 1.506 | 1.367 | 1.155 |
    | 1.995 | 0.00171 | 1.704 | 1.604 | 1.504 | 1.278 |
    | 1.999 | 0.00034 | 1.726 | 1.704 | 1.677 | 1.582 |
    | 2 | 0 | 1.732 | 1.732 | 1.732 | 1.732 |

    Measured before and after the change (the calculations are described
    after difference 15): of 102 261 thermal currents by method C none
    changed; of as many with `topology="radial"` 40 did, at one bus each
    of the random networks of two seeds (bus 6 of seed 1 and bus 7 of
    seed 26, each seed generated twice, without and with power station
    units), where the peak factors are 1.9908 and 1.9924. They were the
    initial current and are 1.17 to 1.69 times it now; all 40 are the
    formula with the factor of `R/X` of their row to 1e-12. Every other
    thermal current of these two methods has the bits it had.

    **A reactance below zero at the fault.** *Added the same day, after
    the review of this work.* A ratio `R/X` below zero is not only a
    negative resistance. With a positive resistance it is a reactance
    below zero at the fault: a series capacitor that outweighs the
    reactance in front of it, which a line or an impedance element with
    a negative reactance is, in perunit and in pandapower. "Taken as 2"
    holds there too, and there it is a convention and not the heat of a
    circuit: with a positive resistance nothing in the circuit grows.
    Two things follow from it.

    The thermal current steps where the reactance at the fault changes
    its sign. A feeder with `R/X = 0.1` behind a capacitor that leaves
    +1e-8 ohm at the fault has the factor 1.02 and `Ith = 1.0013 I"k` at
    1 s; with -1e-8 ohm left the factor is without bound, `m = 2` and
    `Ith = 1.7321 I"k`: 73 % more, for the same initial current through
    the same resistance. It is the step that the peak factor has at
    `X = 0`, and that `ip` had before this work and has now (1.02 on one
    side and no bound on the other; under method B 1.173 and 2.0).
    Until this work the thermal current did not show it, being the
    initial current on the capacitive side, as pandapower's is. Where
    the capacitor cancels the reactance exactly, the reactance at the
    fault is what rounding leaves of it, some 1e-16 ohm, and its sign
    decides between the two values.

    And the value is neither the heat of the circuit nor a bound of it.
    The circuit of that example worked out exactly (the feeder's
    resistance and inductance and the capacitor in series, switched on
    at the worst angle; the calculation is written out in the test),
    `Ith` over the steady-state current:

    | `X` at the fault | `X_C / X_L` | circuit, `Tk` 0.02 s | 0.1 s | 1 s | perunit at these durations |
    |---:|---:|---:|---:|---:|---:|
    | +1 ohm | 0.622 | 0.748 | 1.112 | 1.013 | 1.272, 1.063, 1.006 |
    | -1e-8 ohm | 1.000 | 0.165 | 0.544 | 0.951 | 1.732 |
    | -1 ohm | 1.378 | 0.675 | 1.185 | 1.018 | 1.732 |
    | -2 ohm | 1.755 | 1.236 | 1.242 | 1.027 | 1.732 |
    | -7.95 ohm | 4 | 1.992 | 1.489 | 1.062 | 1.732 |
    | -21.19 ohm | 9 | 2.772 | 1.934 | 1.134 | 1.732 |

    With a capacitor of up to 1.76 times the reactance in front of it
    perunit is 39 % to 218 % above the circuit at 0.1 s and 69 % to 82 %
    above at 1 s; with a larger one and a short fault it is below the
    circuit (2.772 at nine times the reactance and 0.02 s). pandapower
    writes the initial current in every row below zero: between 12 % low
    and 5 % high at 1 s, and 33 % to 64 % low in the last two rows at
    0.02 and 0.1 s. The first row shows that the factor of `R/X` is not
    the circuit's on the inductive side of a series capacitor either,
    in both programs. The factors describe a resistance and an
    inductance; a fault behind a series capacitor is outside what they
    describe, and `ith_ka` there is a marker more than a result. What
    `m` should be there is left to the project lead: row 9 of
    [Open against the standard](#open-against-the-standard).
    Pinned: `the_factor_m_is_the_heat_of_the_decaying_component` (unit
    test of `perunit-compile`; the formula against the integral, the
    limit, factors above 2, infinite and NaN);
    `the_thermal_current_has_no_step_and_ends_at_sqrt_3_without_resistance`,
    `a_factor_above_2_is_taken_as_2_for_the_heat` and
    `where_the_reactance_at_the_fault_changes_its_sign_the_thermal_current_steps`
    (`tests/thermal_current.rs`); in `python/tests/test_thermal_current.py`
    a feeder without resistance (45.4545 kA for pandapower's 26.2432 kA),
    one with `R/X = 0.002` by hand (38.7124 kA at 1 s, 44.5894 kA at
    0.1 s), the sweep through `R/X = 0.00342`, a line with a negative
    resistance, the feeder behind a series capacitor with both programs
    on either side of `X = 0`, and the circuit of the table above.
15. **Under method B for meshed networks `m` is found with the factor of
    `R/X` at the fault, without the 1.15.** Method B gives the peak
    current the factor `1.15 kappa(b)`, `kappa(b) = 1.02 + 0.98
    e^(-3 R/X)` of the impedance at the fault, limited to 1.8 at low
    voltage and 2.0 above. perunit finds `m` with `kappa(b)` itself, also
    where it is above 1.8 at low voltage (`R/X` below 0.076): the limits
    belong to the product. So `ith_ka` of `kappa_method="B"`,
    `topology="meshed"` is that of `topology="radial"`, bit for bit, at
    the buses and in the branch tables, for every kind of fault; `ip_ka`
    is what it was. pandapower finds `m` with the factor of its peak
    current, `1.15 kappa(b)` with the limit, and writes `m = 0` where
    that is above 1.99, which is every bus of 1 kV and above (a bus of
    exactly 1 kV has pandapower's limit of 2.0: difference 8) with `R/X`
    below 0.1072: there its thermal current is the initial current, and at
    `R/X = 0.1072` it steps to 1.364 times it at 1 s and 1.677 times it
    at 0.1 s. `Ith / I"k` at 50 Hz above 1 kV:

    | `R/X` | `Tk` s | perunit (method B, and radial) | pandapower, method B | perunit against pandapower | one branch of that `R/X` |
    |---:|---:|---:|---:|---:|---:|
    | 0.03 | 0.1 | 1.393 | 1.000 | +39.3 % | 1.378 |
    | 0.03 | 1 | 1.055 | 1.000 | +5.5 % | 1.052 |
    | 0.10 | 0.1 | 1.158 | 1.000 | +15.8 % | 1.148 |
    | 0.10 | 1 | 1.017 | 1.000 | +1.7 % | 1.016 |
    | 0.11 | 0.1 | 1.144 | 1.642 | -30.3 % | 1.135 |
    | 0.11 | 1 | 1.015 | 1.253 | -19.0 % | 1.014 |
    | 0.15 | 0.1 | 1.108 | 1.336 | -17.0 % | 1.101 |
    | 0.15 | 1 | 1.011 | 1.043 | -3.0 % | 1.011 |
    | 0.20 | 0.1 | 1.082 | 1.193 | -9.3 % | 1.077 |
    | 0.20 | 1 | 1.009 | 1.021 | -1.2 % | 1.008 |
    | 0.30 | 0.1 | 1.056 | 1.103 | -4.3 % | 1.052 |
    | 0.30 | 1 | 1.006 | 1.011 | -0.5 % | 1.005 |
    | 0.50 | 0.1 | 1.034 | 1.057 | -2.1 % | 1.031 |

    The last column is no result of either program: the heat of a
    component that decays with the time constant `X / (omega R)` of a
    single branch, integrated, which the formula with `kappa(b)` follows
    within 1.1 % in the rows of this table (no bound beyond them: 1.12 %
    at `R/X = 0.045` and 0.1 s). At low voltage pandapower's limit is 1.8,
    and with `R/X = 0.05` its thermal current is 1.022 times the initial
    current at 1 s where perunit's is 1.034 times it.
    Measured before and after the change, at every bus of the networks
    described below: the 9 399 thermal currents of method B that were the
    initial current are 1.004 to 1.690 times what they were (median
    1.023). Of the 62 709 others, 62 397 are lower, down to 0.684 times
    what they were (median of these 62 709: 0.993; of all 72 108:
    0.996); 300 are higher, up to 1.217
    times, at buses where the factor of the peak current is the 1.8 of
    low voltage (read from the row for 282 of them; at the other 18 a
    converter adds to the peak current); 12 are what they were, at the
    bus of a doubly-fed machine.
    Pinned: `the_thermal_current_of_method_b_has_the_factor_of_the_fault_itself`
    and `a_factor_that_a_machine_prescribes_is_that_of_the_heat_in_every_method`
    (unit tests of `perunit-compile`); in `tests/thermal_current.rs` the
    bus table, the lines of a fault, the four kinds of fault and a hand
    calculation at a feeder's bus (27.124002 kA for 26.243194 kA at
    0.5 s); in `python/tests/test_thermal_current.py` a network of seven
    buses with the sizes against pandapower at each (from 3.2 % below to
    2.6 % above at 1 s), feeders at 0.4 kV, 1 kV and just above, 60 Hz,
    a doubly-fed machine, the unbalanced faults, the branch tables, 35
    situations of sources and branches, and a network with power station
    units.

    **What it is against the heat itself, in a mesh.** *Added the same
    day, after the review of this work.* The table above measures the
    decision against pandapower and against one branch. In a mesh whose
    branches differ in `R/X` the decaying components of the branches
    decay each at its own rate, and `R/X` at the fault is nearer the
    branch that loses its component first. The simplest such mesh, two
    feeders of the same reactance at one bus, with the heat of the two
    components integrated as they are (a model derived in the test, not
    taken from the standard), `Ith / I"k`:

    | `R/X` of the two | `Tk` s | integrated | perunit, method B and radial | 1.15 times that factor (pandapower's method B) | perunit, method C |
    |---|---:|---:|---:|---:|---:|
    | 0.05 and 1 | 0.1 | 1.126 | 1.046 (-7.1 %) | 1.080 (-4.1 %) | 1.098 (-2.5 %) |
    | 0.05 and 1 | 1 | 1.014 | 1.005 (-0.9 %) | 1.008 (-0.5 %) | 1.010 (-0.4 %) |
    | 0.03 and 3 | 0.1 | 1.299 | 1.056 (-18.7 %) | 1.103 (-15.0 %) | 1.190 (-8.4 %) |
    | 0.03 and 3 | 1 | 1.040 | 1.006 (-3.3 %) | 1.011 (-2.8 %) | 1.021 (-1.8 %) |
    | 0.1 and 0.1 | 0.1 | 1.148 | 1.158 (+0.9 %) | 1.732 (+50.9 %), pandapower 1.000 | 1.158 (+0.9 %) |

    So in such a mesh the thermal current of method B is too low, by
    7 % at 0.1 s where the branches differ by a factor of 20 in `R/X`
    and by 19 % where they differ by 100; 1.15 times the factor
    is too low there as well, and far too high where the branches agree;
    method C is closer and too low too. (pandapower's own method C
    takes two feeders at one bus as one impedance and gives what
    perunit's method B gives there: difference 2.) Over 4000 random pairs of
    branches (reactances within a factor of 10 either way, `R/X` from
    0.01 to 3.2, durations from 0.05 to 3 s; a script that is not in
    the repository) the decision was more than 5 % low in 12 % of them
    and at worst 25 % low, method C in 7 % and at worst 16 % low,
    pandapower's method B in 24 % and at worst 39 % low. Pinned:
    `test_two_feeders_that_differ_in_r_over_x_give_the_caveat_of_method_b_its_size`
    (`python/tests/test_thermal_current.py`), for every value of the
    table.

What stays as it was: `ip` in every method; the factor that a doubly-fed
machine gives for a fault at its bus, which stands for the peak current
and for `m` in every method, in pandapower too (measured: 1.7 given,
`ith_ka / ikss_ka = 1.013921` at that bus by all three methods in both
programs); difference 4.

How the comparisons with pandapower go on: `python/tests/thermal_current.py`
rewrites the thermal currents of pandapower's result tables to what
perunit gives on purpose, from pandapower's own numbers and the network
and nothing of perunit, and the tests then compare every column at the
tolerance they had. Before it changes a value it checks that pandapower's
own is the formula at 50 Hz with the factor of pandapower's peak current,
or the initial current above 1.99; that held on every network it was
used on. Where no difference is declared (50 Hz, not method B, a factor
up to 1.99) it leaves pandapower's value as it is, bit for bit.
Without it 14 tests of the five files that compare with pandapower
fail, all on thermal currents and on nothing else: 13 under method B,
which this work did not change otherwise, and
`test_the_thermal_current_follows_the_frequency` at 60 Hz with the
default method (difference 4, the frequency of the network), to which
it added two comparisons. With it none does, and no tolerance was
changed.

Written down before and after the change, value by value: 38 352 calls
of `perunit.calc_sc` on 379 networks (220 random networks with
zero-sequence data and 120 without, half of each with power station
units, 54 with three-winding transformers and impedance elements; the 35
situations of the test suite; the complete network of IEC TR 60909-4
with and without its reactor; the network built for power station units,
twice; 68 of them at 60 Hz), the four kinds of fault, highest and lowest
currents, the three ways to the peak factor, durations of 0.1, 1 and
3 s, at every bus with `ip` and `ith`, and the branch tables of a fault
at one or two buses. 29 568 calls are calculated and 8 784 refused, with
the same words before and after. Of the 5.3 million values in 66 858
tables, every one that is no thermal current has the bits it had; the
thermal currents of method C and of radial networks changed as said
under difference 14 and nowhere else; those of method B have the bits of
the calculation with `topology="radial"` after the change, at every bus
(74 472 values) and, calculated again with the same duration, in the bus
and line tables of 2 854 calculations with branch results (20 395
values). The scripts are not in the repository.

## What it does not do

- **Unbalanced faults** (line-to-earth, line-to-line, with earth). They
  need zero-sequence data that the model does not hold: lines, the vector
  groups and earthing of transformers, neutral earthing. Earth-fault
  protection cannot be set with this.
- **Power station units** (`K_S`, `K_SO`): refused.
  *No longer so since 2026-12-22: see the [G report](G.md).*
- **The superposition method** with the voltages of a power flow
  (`use_pre_fault_voltage`).
- **The breaking current `Ib` and the steady-state current `Ik`**, which
  pandapower does not compute either. `ip` and `Ith` are those of a fault
  far from generators: near a generator the decay of its contribution is
  not modelled, and `Ith` is then too high rather than too low.
- **Method B with `topology="auto"`**, which needs a search of all paths
  from a bus to the sources.
- **`res_ext_grid_sc`, `res_gen_sc`, `res_sgen_sc`, `res_switch_sc`**: what
  each source feeds is not written.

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
  source, as in pandapower: an upper bound, not a phasor sum.

## Evidence

| What | Compared with | Result |
|---|---|---|
| Feeder, lines, two transformers; highest and lowest; `ip` by three methods; `Ith`; fault impedance; 6 % tolerance | pandapower | equal, 2e-14 |
| 35 situations of sources, branches, switches, islands | pandapower | equal |
| 300 random networks, `res_bus_sc` | pandapower | no difference |
| 400 random networks, branch tables for one fault | pandapower | 338 equal, 62 on which pandapower fails |
| Network of IEC TR 60909-4 without generators, `I"k` and `ip` by method C at five buses | values from PowerFactory, as given in pandapower's test file | largest difference 9e-5 kA in 40 kA |
| The feeder alone | its own short-circuit power | exact |
| A fault's branch currents | sum to the fault current; voltage zero at the fault | to 1e-9 |

*Added 2026-12-23: `Ith` in the first row and in the random networks is
compared with pandapower's put right for the differences 14 and 15 since
that day. The first row has method B in it, and the random networks draw
it for 15 % of the seeds.*

Tests: `python/tests/test_calc_sc.py` and `test_iec60909_4.py`, 114 tests, 60 of the random
networks for buses and 60 for branches among them; unit tests of the
solver and of the standard's factors in the crates.
*Added 2026-12-23, for the differences 14 and 15:
`python/tests/test_thermal_current.py` (93 tests with their parameters,
17 of them added after the review), `tests/thermal_current.rs` (9, of
them 3 after the review) and seven unit tests of `perunit-compile` (3
after the review); `python/tests/thermal_current.py` is the helper of
the comparisons.*

The check against PowerFactory's values is in the test suite since the
project lead decided on the port: `python/tests/test_iec60909_4.py`, with
the network taken from pandapower's `test_iec60909_4.py` (BSD-3-Clause,
licence beside the test) at the commit and file hash that the lead's
collection of cases (`BMGBMZZZZZ/cases`, `public/iec60909`) pins. That
collection holds no network data of its own for IEC 60909: it runs
pandapower's tests on the full network, with power station units and a
line-to-line fault, which perunit does not model. Of the upstream tests
only the one without generators can be run here.
*No longer so since 2026-12-22: the complete network and the other
upstream tests run, and the values quoted for them are compared in the
[G report](G.md). Corrected 2026-12-23: that the values of this check
are PowerFactory's is said by the name of their lists (`_pf`) alone; see
the note in the summary.*

What the evidence does not cover: no result was compared with a hand
calculation from the standard itself or with its worked examples directly;
the generators' factor `K_G` and the asynchronous machines are checked
against pandapower only.

## Open against the standard

Where perunit does what pandapower does and the reviewer doubts that it is
what IEC 60909-0:2016 says. Neither the author nor the reviewer had the
text of the standard at hand; the confidence is the reviewer's. These are
questions for someone with the standard open, not established defects.

| # | What both do | Doubt | Size |
|---|---|---|---|
| 1 | `K_T = 1` for the lowest currents (the default; `kt_at_min=True` applies it, see below) | medium: no sentence is known that suspends the factor for the minimum; `K_G` keeps `c_max` there | 2.2 % lower at 20 kV in the test network, 0.8 % higher at 0.4 kV, which is not the safe side for a minimum |
| 2 | The fictitious resistance of a generator is used in method C only; the radial factor and method B take the real resistance | high that the standard gives it for the peak current whatever the method | small unless the real resistance is far from 0.05 to 0.15 `X"d` |
| 3 | With a fault impedance, method C does not scale the fault's reactance to the equivalent frequency | the standard knows no fault impedance; the extension is inconsistent | peak factor 1.795 against 1.746 in a case with `R/X = 0.1` throughout |
| 4 | The currents of converters add as phasors among themselves, and by magnitude to the current of the voltage source | medium: the formula may be meant with absolute values throughout | 6e-5 with default angles; more with given angles |
| 5 | For the lowest currents motors and converters are left out, asynchronous and doubly-fed generators are kept | low: whether the standard wants a manufacturer's minimum current for converters | the converters' whole contribution |
| 6 | The peak factor of a doubly-fed generator replaces that of the whole current for a fault at its own bus, and does nothing elsewhere | medium: it belongs to the machine's own contribution | not measured |
| 7 | `K_T` of a three-winding transformer takes `c_max = 1.1` for all pairs, also with a low-voltage side at 6 % | low | 5 % of that pair's impedance |
| 8 | *Added 2026-12-23. perunit alone, by decision (difference 15):* under method B for meshed networks the factor `m` of the thermal current is found with the factor of `R/X` at the fault, not with 1.15 times it | which factor the standard means for `m` under method B cannot be settled without its text. In a mesh whose branches differ in `R/X`, the ratio at the fault at power frequency understates the time constant of the aperiodic component, which is what the 1.15 is for, so `m` is too low there. Method C, the default, is closer in such a mesh and too low as well; neither is on the safe side there | `Ith / I"k` with the factor of `R/X` and with 1.15 times it, limited to 2 and `m` continuous: 1.108 and 1.336 at `R/X = 0.15` and 0.1 s, 1.011 and 1.043 at 1 s; 1.056 and 1.103 at `R/X = 0.3` and 0.1 s; with `R/X` below 0.103 the product is at its limit and gives `sqrt(3)` for any duration, where the factor of `R/X` gives 1.158 at `R/X = 0.1` and 0.1 s (table under difference 15). *Added the same day after the review:* against the heat itself, for two feeders of `R/X` 0.05 and 1 at one bus: method B 7.1 % low at 0.1 s and 0.9 % at 1 s, 1.15 times the factor 4.1 % and 0.5 % low, method C 2.5 % and 0.4 % low; for 0.03 and 3: 18.7 %, 15.0 % and 8.4 % low at 0.1 s; where the branches agree the factor of `R/X` is 0.9 % high and 1.15 times it 51 % high (second table under difference 15) |
| 9 | *Added 2026-12-23 after the review. perunit alone, by decision (difference 14):* a peak factor above 2 is taken as 2 for the thermal current, also where it comes from a reactance below zero at the fault with a positive resistance (a series capacitor that outweighs the reactance in front of it) | the factors of the standard describe a resistance and an inductance, and what it says of a fault behind a series capacitor is not known here. `m = 2` there is a convention: it is not the heat of the circuit, it is no bound of it, and it makes the thermal current step by 73 % where the reactance at the fault changes its sign, as the peak factor does. pandapower writes the initial current there, which is no result either. The alternatives are for the project lead: the factor 1.02 of a circuit without reactance for every reactance at or below zero, which removes the step; or to refuse `ith` at such a bus | for a feeder with `R/X = 0.1` behind the capacitor, `Ith` over the steady-state current of the circuit itself is 0.54 to 1.24 at 0.1 s and 0.95 to 1.03 at 1 s with a capacitor of up to 1.76 times the reactance, where perunit writes 1.732; 1.99 at 0.02 s with one of 4 times and 2.77 with one of 9 times (table under difference 14) |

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

Not changed: an extended ward without impedance is still refused, though
ward equivalents take no part; a switch at a three-winding transformer is
refused as in the power flow. `solve_faults` does not check values that
are finite and make no sense (a negative voltage factor, a fault impedance
that cancels the network's).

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

Left open, for whoever picks this up: rows 2 to 7 of "Open against the
standard", and row 1's default.

## Decided by the project lead (2026-12-23)

On the factor `m` of the thermal equivalent current, each in answer to a
question that showed the sizes (the table under difference 15 and the
factors above 1.99 under difference 14):

1. **`m` is continuous**: "改为连续公式" (change to the continuous
   formula). The formula is followed up to a peak factor of 2, where
   `m = 2` is its limit, instead of `m = 0` above 1.99. Difference 14.
2. **Under method B for meshed networks `m` is found with the peak factor
   without the 1.15**: "不含 1.15 的峰值系数" (the peak factor that does
   not contain the 1.15), which is the factor of `R/X` at the fault.
   Difference 15.

What follows from the two. This is the reading of whoever prepared the
work (the orchestrator of the session). It is not in the lead's words,
and the lead has not confirmed it point by point:

- **No limits either.** The limits of method B, 1.8 at low voltage and
  2.0 above, belong to the product `1.15 kappa(b)`; `m` is found with
  `kappa(b)` as it is, also above 1.8 at low voltage.
- **`ip` is unchanged**, in every method.
- **`ith_ka` of `kappa_method="B"`, `topology="meshed"` is `ith_ka` of
  `topology="radial"`, bit for bit**; `ip_ka` differs as before.
- **A factor above 2 is taken as 2**, so `m = 2`. A ratio `R/X` below
  zero gives one; the formula would then describe a component that
  grows. Where the factor is infinite (an impedance that rounding has
  destroyed: [G report](G.md#absurd-values-of-a-unit)) `ith_ka` is
  `sqrt(3) ikss_ka`, finite, whatever `ip_ka` is; where it is NaN,
  `ith_ka` is NaN.
- Methods C and radial change only above a factor of 1.99.
- The factor that a doubly-fed machine gives its bus is used for `ip`
  and for `m` in every method, as before and as in pandapower (measured).
- `m` stays that of the network's frequency (difference 4).
- Unbalanced faults take the factors of the three-phase fault at the
  bus, for `m` as for `ip`.

No option was added, and no decision record written: one function holds
the decision (`thermal_factor_at` in
`perunit-compile/src/short_circuit.rs`), and to find `m` with the
product instead is a change of that function. An option that selects
the other reading would be the alternative; it is left to the project
lead, with row 8 of "Open against the standard".

Not checked: anything against the text of IEC 60909-0, which was not at
hand, the formula of `m` included; anything against a third program.
The thermal currents that differ from pandapower's are checked by hand
calculations written out in the tests, and against a numerical
integration of the decaying component.

One thing in the code that the decisions do not ask for: `m` is
calculated with the expression it had (`exp(2x) - 1`) up to a factor of
1.99 where `x` is -0.001 or below, and with `expm1(2x)`, which keeps its
digits as `x` goes to zero, above 1.99 and wherever `x` is nearer zero
than that. With `expm1` for every factor, 40 of 259 473 thermal currents
of the calculations above would differ in their last bit (2.2e-16, all
at 0.1 s); the two expressions were kept so that no thermal current of a
factor up to 1.99 changed at all for a fault of a millisecond or more at
50 and 60 Hz (three milliseconds at 16.7 Hz). A unit test holds that by
the bits, and that `expm1` would give others
(`up_to_a_factor_of_1_99_m_of_a_fault_of_a_millisecond_or_more_has_the_bits_it_had`).
Where the two meet, at `x = -0.001`, they agree to 2e-13. Whether to use
`expm1` throughout, at the price of those last bits, is open.

## Review of the differences 14 and 15

Two reviewers on 2026-12-23, independent of the author and of each other,
each with the code, the brief and the means to run perunit and pandapower;
one for the numbers and one for the code, with mutants of the source.
Neither found a thermal current of a fault of a millisecond or more that
was not what the decisions say; the fault of almost no duration, below,
is the exception. What they found, and what was done the same day:

- **A reactance below zero at the fault** (a series capacitor) was in no
  document and in no test through `calc_sc`, the value there has a step
  of 73 % at `X = 0`, and the reason given for it ("a component that
  grows") is not what the circuit does. All true. The value is a
  consequence of a decision and was kept; it is now said, measured
  against the circuit and pinned (difference 14), and what it should be
  is row 9 of [Open against the standard](#open-against-the-standard).
  The reviewer's remark that the value "errs on the safe side" holds in
  the table there for a capacitor of up to 1.76 times the reactance in
  front of it, and not for one of four times.
- **A fault of almost no duration.** As first written, the old expression
  `exp(2x) - 1` was used for every `x` up to a factor of 1.99, and it
  loses its digits as the duration goes to nothing: `m` was 0 for a fault
  of 1e-17 s, where its limit is 2, above 2 at 1e-12 s (2.0000016 at a
  factor of 1.8), and stepped at a factor of 1.99. No fault is that
  short; `calc_sc` accepts every positive duration. Corrected in
  `thermal_m`: `expm1` wherever `x` is above -0.001. Since then `m` is at
  most 2 and has no step at 1.99 for every duration: of 19.6 million
  values scanned (16.7, 50 and 60 Hz, factors from 1.0005 to 2,
  durations from nothing to 1000 s, ten to a decade; a program that is
  not in the repository) 245 421 were above 2 before and none is after.
  For a fault of 1e-9 s the thermal current changed in its eighth
  digit; from a millisecond on (three at 16.7 Hz) no bit changed. Tests:
  `the_shorter_the_fault_the_nearer_m_is_to_2_at_every_factor` (unit),
  `test_a_fault_of_almost_no_duration_has_the_whole_decaying_component_at_every_factor`.
- **Mutants that the tests did not kill.** With 50 Hz written into the
  branch tables or into the unbalanced results, with the factor of
  another row taken for the branch tables or for the unbalanced results
  where a doubly-fed machine prescribes one, and with `expm1` for every
  factor, no test failed. The code was right in all five; tests were
  missing. Added: the lines of a fault and the three unbalanced kinds at
  60 Hz, and at the bus of a doubly-fed machine, in
  `tests/thermal_current.rs` and `python/tests/test_thermal_current.py`,
  each with a hand calculation and the comparison with pandapower where
  pandapower has the value; and the unit test of the bits named above.
  The five mutants and twelve more (among them 1.15 times the factor
  under method B, the factor of method C under method B, `m = 0` above
  1.99, a factor above 2 not taken as 2, the limit 1.8 kept for `m`,
  the expression as it was first written) each fail a test of the Rust
  suite now; the first four of the five and the ones in parentheses
  fail `python/tests/test_thermal_current.py` too. The fifth, `expm1`
  for every factor, is a difference in the last bit that no test in
  Python sees; the unit test of the bits holds it. The mutants were
  made on a copy and are not in the repository.
- **The caveat on method B had no size**, and method C, recommended
  there, is too low in such a mesh as well. Measured and pinned: the
  second table under difference 15, row 8.
- **Numbers and words**: 1.145 for 1.144 in the table of difference 15;
  "two buses of two random networks" and "34 of them" for what is one
  bus each of two seeds, each generated twice, and all 40; "13 tests"
  for 14; "above 1 kV" for "1 kV and above"; a median said of all that
  is that of a part; "within 1.1 %" said without its range; a comment in
  `sequence_results.rs` that could be read as a claim about the
  standard. Corrected in place.
- **The check of the regression used for this work** (a script that is
  not in the repository) could not fail on a wrong thermal current: it
  printed the differences from the formula and judged none of them. The
  claim in this report does not rest on it but on the comparison of the
  dumps described above and on the tests. The script was made to judge
  (the formula to 1e-12 at the buses, the lines of a fault against its
  bus, method B against a radial calculation of the same duration by
  the bits, and networks of its own for 60 Hz, low voltage, no
  resistance, a reactance below zero, a doubly-fed machine and the
  unbalanced kinds of fault); so made it passes on the code as it is
  and fails on each of twelve mutants, every one named above but the
  two that differ in the last bit or only for a fault of almost no
  duration.

With the work and these corrections `cargo xtask check` runs 212 Rust
tests (196 before the work, 206 when it was reviewed) and
`cargo xtask python` ends with 828 passed, 136 skipped (735 passed
before the work, 811 when it was reviewed).

**Verified the same day** by a third party, independent of the author,
of the two reviewers and of whoever corrected: with the reviewers'
scripts and its own, a module built from a copy of the tree, an oracle
of its own, and 360 further random networks (40 200 calls, 10.1 million
values: every value that is no thermal current has the bits it had;
under method B all 99 632 thermal currents have the bits of the radial
calculation; with method C and in radial networks the only changes at a
millisecond or more are currents that were the initial current above a
factor of 1.99). Of the 15 findings of the two reviews it found 14
fixed and one fixed in its count and wrong in a clause; the one
sentence that was not adopted ("errs on the safe side") it found
rightly left out, by its own integration of the circuit (1.99 and 2.77
times the steady-state current for a capacitor of four and of nine
times the reactance at 0.02 s, above the 1.732 here). Its own five
findings, and what was done:

- The sentence above about the 14 tests that fail without the helper
  said "under method B or above a factor of 1.99" of all of them; the
  fourteenth fails at 60 Hz with the default method. Corrected.
- Two sentences of this section lacked a qualifier the report has
  elsewhere (the fault of almost no duration; three milliseconds at
  16.7 Hz). Corrected.
- The doc comments on `thermal_m` and `Currents.thermal_s` were inexact
  at the two ends of the factor for a duration that is none: at a factor
  of 2 `m` is 2 whatever the duration, and at exactly 1 a duration of
  zero gives no number. Said so now, and both held by the unit test
  `a_duration_that_is_none_gives_what_the_formula_has_there`.
- The place where the two expressions of `m` meet was held from one
  side only: with the seam at `x = -0.0009` no test failed. The unit
  test of the bits now also takes 72 points between -0.001 and -0.0009,
  whose bits have to be those of `expm1`; that mutant fails it.
- An equation number and a figure number of IEC 60909-0 in
  `short_circuit.rs`, older than this work, stood beside "the text was
  not at hand". Both are marked as recalled now.

None of the five touches a result. The two gates ran once more on the
tree as it was committed, with the counts above.

Found after that commit, when the macOS job of the continuous
integration did not get a machine and the new tests were read for what
they ask of another machine's mathematical library: one assertion of the
unit test `the_factor_m_is_the_heat_of_the_decaying_component` asked that
`m` does not fall between a factor of 1.99 and the next numbers above
it, to the last bit. `m` rises by 8 units in the last place there at
0.01 s, and the expression that is kept up to 1.99 is rounded by up to
50 of them: the assertion held on Linux and on Windows by how one value
of `exp` is rounded. It now allows that rounding (1e-13); that there is
no step is held to 1e-12 as before. A hand value of the test beside it
got its last two digits. No other assertion of the new Rust tests
depends on the rounding of a library function in its last bits; the
ones that compare bits compare two calculations of the same program.

Not done by the review or the verification: the text of the standard, a
third program.
