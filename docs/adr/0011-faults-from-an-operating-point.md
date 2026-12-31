# ADR-0011: Faults from an operating point, and the table `converter`

- Status: Accepted in the code, to be confirmed by the project lead
- Date: 2026-12-29
- Deciders: project lead

## Context

`calc_sc` follows IEC 60909-0:2016. One equivalent voltage source at the
fault drives it, loads are neglected, and a converter is a source of a
current that does not depend on the voltage, added by magnitude to the
highest currents. That rates switchgear. It does not answer three questions
that a microgrid or a data centre with its own storage asks:

1. **What flows in an island that converters alone supply?** There is no
   impedance to put behind the equivalent source. Until now perunit gave
   the sum of the limits, and the study counts such a network as safe by it
   (framework 7.2).
2. **What is the lowest current a protection has to see?** The edition of
   2016 counts no converter there. In an island that is no current at all.
3. **What do converters add to an earth fault, and what voltage is left?**
   A current source that keeps its current at 0.98 of the nominal voltage
   raises the earth-fault current behind a neutral resistor three times
   over ([S report](../reports/S.md)), which no converter does.

The question: how is a fault calculated whose sources carry a limited
current, and where does what a converter does live in the model?

What the standards say was looked up in extracts and in the words of
others; none of the texts was at hand. IEC 60909-0:2016 and the edition of
2026 take converters as current sources whose value the manufacturer gives,
and make no difference between those that form a grid and those that follow
one. GB/T 44659.3-2024 calculates storage stations by an iteration with the
node voltages, with a positive-sequence current that follows the dip and an
impedance for the negative sequence, and leaves storage out of the lowest
currents. Nothing was found in either about an island without machines.

## Options

1. **Converters as constant currents in the network of IEC 60909**, without
   loads. No new model. In an island whose converters are all at their limit
   the result is `sum(k In)` at every bus, whatever the network looks like:
   the bound again, and no voltage that would mean anything.
2. **The iteration of framework 7.2**: a voltage source until its current is
   above the limit, then a current source of `k In`. The same network, so the
   same answer; a current source needs an angle, and "purely reactive
   against its own terminals" has no solution in an island, where nothing
   else fixes the angle; and to swap the model of a source from one round to
   the next need not come to an end.
3. **Superposition on a power flow, with the limits as equations**: the
   network as it runs, loads included; every converter a function of the
   voltage at its terminals that is continuous at the limit; solved by
   Newton's method. The cost: a power flow comes first, what each converter
   does has to be given, and the result is no method of a standard.
4. **A simulation in the time domain.** What decides in the end how a
   control behaves. Another program.

## Decision

Option 3, as a function beside `calc_sc` and not as an option of it:
`perunit.calc_fault`. What is linear in the network answers with currents in
proportion to the change of the voltages ([what every element
does](../../crates/perunit-compile/src/superposition.rs)); no voltage factor
drives the fault and no correction factor is applied, since both stand for
an operating point that is not known.

What a converter does is a table of perunit's own under the rules of
[ADR-0010](0010-extension-tables.md), `net.converter`, one row for every
storage, static generator, generator or external grid that is a converter:

| Column | Meaning |
|---|---|
| `element_type`, `element` | which element it is |
| `control` | `"grid_forming"` or `"grid_following"` |
| `sn_mva` | rated power, if the element has none or another |
| `k` | largest current of a line, as a multiple of the rated one |
| `r1_pu`, `x1_pu` | grid-forming: the impedance it holds the voltage from before the fault behind |
| `k_factor`, `vm_support_pu` | grid-following: reactive current it adds per unit of voltage below that voltage, or without a value below the one before the fault |
| `angle_reference` | grid-following: whether active and reactive refer to the voltage before the fault or during it |
| `x2_pu` | the reactance shown to the negative sequence; none given, no such current |
| `vm_block_pu` | the voltage below which it stops |
| `in_service` | whether the row counts |

Three choices in it are ones of engineering, not of arithmetic:

- **There is no default for what decides the result.** `k`, `x1_pu` and
  `k_factor` have to be given. A converter without a row is an error, not a
  source with typical data.
- **At the limit a grid-forming converter keeps the angle of its current**
  and makes it smaller, the positive and the negative sequence by one factor,
  so that the largest line current is `k In`: as if its reactance had grown.
  Controls that give one axis or one sequence priority, or that freeze an
  angle, do something else.
- **A grid-following converter gives reactive current priority**, and active
  current what is left of the limit.

A result without a solution is not made up: with `angle_reference =
"terminal"` there may be none, and the fault is then reported as not solved.

## Evidence

`python/tests/test_calc_fault.py` (`cargo xtask python` runs it with all the
others) and `cargo test --test superposition`:

| Against | What | Apart |
|---|---|---|
| hand calculation | a converter at and below its limit, line to line, line to earth, voltage support, a blocked one | 1e-7 |
| the laws themselves: `fault_state.py` checks Kirchhoff's law, every branch, every source and the fault from the tables alone | 96 faults in random networks here; 435 before the merge | 1.1e-7 |
| `calc_sc(case="min")`, whose operating point is a network without load at the nominal voltage | all kinds of fault; 30 144 values before the merge | 1.4e-14 |
| pandapower's superposition method (`use_pre_fault_voltage=True`), no converters | three-phase, with loads, motors, taps; 532 faults before the merge | 1.4e-9 |
| the prototype of the study, written for one network (`run_k4.py`) | 512 faults in eight sections of an island on converters | 2e-7 |
| PowerFactory's complete method, same island | 8 currents, motors as load | 0.12 to 0.20 % |
| the same, motors that feed back | 8 currents; the models of the motor differ | 0.7 to 0.9 % |

The limits the framework asks for hold: with a very large `k` the converter
is a voltage behind its impedance (`without_limits_the_network_is_that_of_machines`
in `perunit-solve`), and one far from the fault does not reach its limit.

## Consequences

- An island on storage has calculated currents. They can be **above**
  `sum(k In)`: motors feed the fault too. In section S006 PowerFactory's
  currents are 15 to 33 % above that sum, so the bound of framework 7.2 is
  none where motors run.
- **The result is that of one operating point.** The highest and the lowest
  current of a plant are the extremes over its operating points, which the
  caller has to go through. `case` only chooses data and whether motors feed.
- **It rests on what the manufacturer gives.** At the limit `k` is the
  result. From 0.05 to 0.20 `x1_pu` moves the three-phase currents of the
  study's island by up to 2.5 %, those of two lines at 10 kV by up to 16 %
  (the study ties the negative-sequence impedance to it). The value for `k`
  is that of the time of interest: many units carry their short-time current
  for a fraction of a second only.
- **Unbalanced faults in an island need something that carries
  negative-sequence current.** If no converter does (`x2_pu` not given),
  loads carry it, and voltages and currents depend on the load of that
  moment. Beside a load or without one it can circulate in transformers of
  unlike ratio in parallel, as that of the zero sequence can, and voltages and
  currents depend on by how much the ratios differ. Without these either, two
  lines joined draw no current, and one to earth none even with an earthed
  neutral. perunit warns in all of these cases (in the second since
  2026-12-31).
- What it does not have: the time before the controls have settled, a peak,
  the current-dependent action of phase-locked loops, transformers that
  saturate, single-phase converters; extended wards and DC lines are refused.
- The effort of one fault grows with the cube of the number of converters in
  its part of the network, but for grid-forming ones below their limit: 4 ms
  with 52 of them in a network of 1354 buses, 14 ms with 100, far more with
  thousands (measured after amendment 1).
- `calc_sc` does not read the table and gives the same results with it
  (ADR-0010).

## Amendment 1 (2026-12-30): several states

An independent review found that the equations of option 3 have several
solutions more often than was thought, and that the one found was not always
a good one. Of 24 000 random faults of one grid-following converter behind
lines, compared with all roots of the equation for its voltage, 1 705 have
more than one state: 122 were given one at a lower voltage than need be and
8 one that no control stays in, and 33 none though there is one. Islands on
cables without load came out with 76 or 200 times their nominal voltage, a
second solution at the limit of the current. What the decision above says of
one or two solutions was wrong.

The options were to take the first state found, as before; the one with the
highest voltage; the one a simulated control settles in; or the one nearest
to the state before the fault. The first depends on where the search starts.
The second is wrong in capacitive islands, where the voltages that limited
currents drive are the highest. The third needs the dynamics of the control,
which no input describes. A simple model of them was run for eight faults
with several states: a phase-locked loop of 1 or 5 Hz ended in the state
nearest to that before the fault in the five in which it kept synchronism;
one of 20 Hz did so in two, ended in a lower one in one, and lost
synchronism in five, though a state exists in all of them. Decided:

- If the linear network is a state, that is taken: nothing drives it to
  another. It is one if no grid-forming converter reaches its limit in it and
  no grid-following one has to change the current it had before the fault.
- Otherwise the one is taken whose voltages at the converters are nearest to
  those before the fault, of those in which a control could stay and in which
  no grid-forming converter has more than one and a half times its nominal
  voltage, if there is such a one. The magnitudes are compared, by the sum of
  the squares of their differences in per unit. The angles are not: a control
  follows them, and by phasors a state at a much lower voltage can be the
  nearer one.
- The currents of the others are named in a warning, not in a table: they
  are no result to rely on, since the search does not find every one
  ([K4](../reports/K4.md) has the counts). Where a converter is below its
  `vm_block_pu` in one of them, that is the current without it.
- The search begins at several voltages and does not follow the states from
  one to the next. Its first form had no negative-sequence voltage in any
  beginning, and in islands on cables with capacitors 1 of 140 faults with
  grid-forming converters was given another state than the nearest; now 1 of
  5 000. Two paths that lead to one state each were tried in its place, the
  limits of the currents lowered little by little and the fault let grow:
  they do not find those that were missed. Where no state is found, up to
  forty random beginnings follow: without them 109 of 4 536 faults with a
  state were said to have none in islands in which grid-following converters
  are left alone.

The price is time. A three-phase fault in the network of 1354 buses takes
4 ms with 52 converters and 14 ms with 100, where the first state found took
0.6 and 2.6; with 100 of them, 48 of which form a grid, 18 ms instead of 2.4,
and a line-to-line fault 70 ms where these carry negative-sequence current. A
fault for which no state is found takes longest, 0.1 to 0.2 s with 100
converters.

The same review found gaps in what happens below `vm_block_pu`. Decided:

- All converters that are below their threshold in one state stop at the same
  instant, as those with equal delays do. Where one that stops later would
  have run on, a warning gives the current with it. Trying every order was
  not considered worth its effort: the orders of ten converters are millions,
  and which one a plant takes is not known.
- A converter that follows the angle of its own voltage and has no state
  stops if its voltage without it is below its threshold. The alternative was
  NaN. Of 6 000 random three-phase faults of at most 1 ohm between a stiff
  grid and a converter with a threshold of 0.3, 3 082 are of this kind where
  the lines are long, and 43 where they are not. But the state in which the
  converter has stopped agrees with `net.converter`, and it is the only one.
- An island in which nothing runs any more has no voltage, also where no
  load is left to say so.

A last one is in the active current of a grid-following converter, the power
before the fault over the voltage. With a bolted fault at the bus of a
converter without active power, a reactive power compensator or a storage
that is idle, both are what rounding leaves of zero, and the quotient was
anything up to the limit: 192 of 600 such faults had a wrong current, by up
to 37 %. Decided: the voltage counts as 0.01 p.u. at least. Generic converter
models for studies of stability have the same bound for the same reason
(REEC_A of WECC, by extracts of its documentation). It changes nothing for a
converter that feeds in more than a hundredth of what its limit allows, since
that takes the whole limit below 0.01 p.u. either way.
